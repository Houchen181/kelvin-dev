"""What a maker's program said as it failed, from Windows' Application log: an unhandled .NET exception (.NET Runtime,
event 1026), a crash (Application Error, 1000) and Windows Error Reporting's entry for it (1001), for that program,
since a call into it began. Read with wevtutil, which every Windows has, as XML (whatever the language of Windows);
reading the Application log needs no administrator.

Field report 2026-12-09: Kelvin asked LightField 6.19 to load the experiment "experiment 7", which isn't saved under
that name. LightField's automation host (AddInProcess.exe) died of an unhandled System.IO.FileNotFoundException ("Could
not find file '...\\experiment 7.lfe'"), and all Kelvin saw was "Failed to read from an IPC Port: The pipe has been
ended"; the agent then made up a cause. A failure that only says the link ended now says what the program's own last
words were, when Windows has them."""
from __future__ import annotations

import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, List, Optional, Sequence

IDS = (1026, 1000, 1001)   # .NET Runtime's unhandled exception, Application Error's crash, Windows Error Reporting
NS = "{http://schemas.microsoft.com/win/2004/08/events/event}"
LOOK_S = 10.0              # the log read, at most
SLACK_S = 5.0              # the log's clock and the call's: an entry this much before the call began still counts
# what a link to a maker's program says when the program on its other end has died (.NET remoting, an IPC pipe)
ENDED = re.compile(r"pipe has been ended|failed to (?:read from|write to) an ipc port|ipc port|remotingexception|"
                   r"appdomainunloaded|has exited|connection was forcibly closed|rpc server is unavailable", re.I)
Run = Callable[[List[str], float], bytes]


def link_ended(error: Any) -> bool:
    """Whether a failure says the program on the other end of the link has gone (ENDED)."""
    return bool(ENDED.search(str(error or "")))


def _query(since: float) -> str:
    when = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(max(0.0, since - SLACK_S))) + ".000Z"
    return "*[System[(%s) and TimeCreated[@SystemTime>='%s']]]" % (" or ".join("EventID=%d" % i for i in IDS), when)


def _run(args: List[str], timeout: float) -> bytes:
    return subprocess.run(args, capture_output=True, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("mbcs" if sys.platform == "win32" else "latin-1", errors="replace")


def recent(programs: Sequence[str], since: float, run: Optional[Run] = None, limit: int = 30) -> List[Dict[str, Any]]:
    """The Application log's entries (IDS) since `since` (seconds since the epoch) that name one of these programs (file
    names, in any case: "AddInProcess.exe"), newest first, each {when, source, id, text}. [] off Windows, and when the
    log can't be read. Never raises."""
    if run is None and sys.platform != "win32":
        return []
    args = ["wevtutil", "qe", "Application", "/rd:true", "/c:%d" % limit, "/f:xml", "/e:Events", "/q:" + _query(since)]
    try:
        root = ET.fromstring(_decode((run or _run)(args, LOOK_S)) or "<Events/>")
    except Exception:
        return []
    wanted = [p.lower() for p in programs if p]
    out: List[Dict[str, Any]] = []
    for event in root.iter(NS + "Event"):
        system = event.find(NS + "System")
        if system is None:
            continue
        provider = system.find(NS + "Provider")
        created = system.find(NS + "TimeCreated")
        number = system.find(NS + "EventID")
        text = "\n".join((d.text or "").replace("\r\n", "\n") for d in event.iter(NS + "Data"))
        if wanted and not any(w in text.lower() for w in wanted):
            continue
        out.append({"when": created.get("SystemTime", "") if created is not None else "",
                    "source": provider.get("Name", "") if provider is not None else "",
                    "id": int(number.text) if number is not None and (number.text or "").strip().isdigit() else 0,
                    "text": text, "data": [d.text or "" for d in event.iter(NS + "Data")]})
    return out


def words(entry: Dict[str, Any]) -> str:
    """One entry, short: .NET's exception with its message ("System.IO.FileNotFoundException: Could not find file
    ..."), or a crash's program, the module it crashed in and its exception code."""
    if entry.get("id") == 1026:
        lines = [ln.strip() for ln in str(entry.get("text") or "").splitlines()]
        start = next((i for i, ln in enumerate(lines) if ln.lower().startswith("exception info:")), None)
        if start is not None:
            said = [lines[start].split(":", 1)[1].strip()]
            for ln in lines[start + 1:]:   # the message lines after it, never its stack (at ...)
                if not ln or ln.startswith("at ") or ln.lower().startswith(("stack:", "exception info:")):
                    break
                said.append(ln)
            return " ".join(s for s in said if s)[:400]
    data = entry.get("data") or []
    if entry.get("id") == 1000 and len(data) >= 7:   # program, version, time, module, version, time, exception code
        return "%s crashed in %s (exception code 0x%s)" % (data[0], data[3], str(data[6]).lower().replace("0x", ""))
    if entry.get("id") == 1001 and len(data) >= 6:   # bucket, its type, the event (APPCRASH...), response, cab, program
        return "%s of %s (Windows Error Reporting)" % (data[2], data[5])
    first = next((ln.strip() for ln in str(entry.get("text") or "").splitlines() if ln.strip()), "")
    return first[:300]


def said(programs: Sequence[str], since: float, run: Optional[Run] = None) -> str:
    """What these programs' last failure since `since` said, as words to add to Kelvin's own (an unhandled exception
    first, else a crash, else Windows Error Reporting's entry); "" when Windows has nothing on them."""
    found = recent(programs, since, run)
    for wanted in (1026, 1000, 1001):
        for entry in found:
            if entry["id"] == wanted:
                text = words(entry)
                if text:
                    return text
    return ""
