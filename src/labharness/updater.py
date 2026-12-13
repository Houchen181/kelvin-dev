"""Kelvin keeps itself up to date, and there is only ever one Kelvin on a computer.

- Where: GitHub releases. Published builds come from the public Kelvin repository (releases and the instrument
  collection, no source); private builds from the source repository, kelvin-dev, public too: no sign-in is needed.
  If GitHub refuses an anonymous look, Kelvin asks through the GitHub CLI (`gh`) signed in on this computer;
  Kelvin never sees its token.
- Which: published builds follow published releases (vX.Y.Z); the private build, which has _private_build.py
  (release.yml writes it for private-v tags), follows private-vX.Y.Z pre-releases. Only a newer version is taken.
- Checked: the download's SHA-256 must match the digest GitHub reports for that file, and on Windows the installer
  must carry a valid Authenticode signature by Kelvin's publisher (PUBLISHER, as release.yml signs it since 0.3.49),
  checked again before it runs; else it is thrown away. The digest comes from GitHub as the file does: whoever could
  publish a release there could otherwise run code on every lab PC that updates by itself.
- Installed: on Windows by the installer, silently, into the same folder with the same app id, so it replaces the
  copy that is there and never adds a second one. It runs after Kelvin closes: when the person quits (automatic
  updates), with Restart to update, or at the next start if Kelvin was not closed properly. Never while a plan,
  the queue, a chat or Claude's computer work is running (the portal checks).
- An install that didn't take is said, with why (the installer's exit code and its log, install-X.Y.Z.json and
  install-X.Y.Z.log in the updates folder), and
  tried again when Kelvin next closes, MAX_TRIES times in all; Restart to update always tries. (Field report
  2026-12-10: 0.3.57 never installed, silently, and was never tried again: a stuck program held Kelvin's files.)
  The installer moves aside a file of Kelvin's that a program which can't end still has open or mapped (kelvin.iss);
  Kelvin deletes those copies once nothing holds them, and names the programs that still do (free_held).
- macOS: Kelvin says that a new version is out and links to it.

Settings (the computer's): updates = auto (download, install on close; the default), ask (say it is there, install
on request) or off."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ._version import __version__

log = logging.getLogger("kelvin")
REPOS = {"stable": "Houchen181/Kelvin", "private": "Houchen181/kelvin-dev"}   # published releases; the source's
TAGS = {"stable": re.compile(r"^v(\d+\.\d+\.\d+)$"), "private": re.compile(r"^private-v(\d+\.\d+\.\d+)$")}
ASSETS = {("stable", "win32"): r"^Kelvin-Setup-(\d+\.\d+\.\d+)\.exe$",
          ("private", "win32"): r"^Kelvin-Setup-(\d+\.\d+\.\d+)-private\.exe$",
          ("stable", "darwin"): r"^Kelvin-(\d+\.\d+\.\d+)-macOS\.zip$"}
INSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{8C0F6E5A-3B7D-4C1E-9A2F-6D5E4B3A2C10}_is1"
# whom release.yml signs Kelvin as (its certificate profile's subject, $publisher there): the only signer whose
# installer Kelvin runs
PUBLISHER = "CN=Richen Xiong, O=Richen Xiong, L=Cambridge, S=MA, C=US"
LIMITED = ("GitHub limits how often one address may ask it without signing in (60 times an hour), and this one is "
           "over that for now (an address a campus network shares reaches it soon): Kelvin looks again later, or sign "
           "in the GitHub CLI (gh) here to look now")
MAX_TRIES = 3   # automatic tries of one version's install (each when Kelvin closes); Restart to update always tries
HELPERS_S = 20  # Kelvin's own helper processes, still ending after it, are waited for this long before installing
# what the installer's exit code says (Inno Setup's "Setup Exit Codes")
EXIT_CODES = {
    1: "the installer couldn't start",
    2: "the installer stopped before installing (was Kelvin still running?)",
    3: "the installer failed as it got ready to install",
    4: "the installer failed while installing",
    5: "the installer stopped while installing: a file it had to replace was in use or couldn't be written",
    7: "the installer found it couldn't install now",
    8: "the installer found it couldn't install before Windows restarts",
}
# the lines of the installer's log that say what went wrong
TELLING = re.compile(r"error|fail|could not|couldn't|unable|in use|abort|cancel|rolling back|defaulting to|"
                     r"using (?:one of )?our files:|moved aside", re.I)
HELD_LIST = "held-files.txt"   # in Kelvin's folder: the files the installer moved aside (kelvin.iss)


class UpdateError(Exception):
    pass


def signature(path: Path) -> Tuple[str, str]:
    """A file's Authenticode signature as Windows judges it, asked of PowerShell's Get-AuthenticodeSignature (as
    release.yml checks its builds): (its status, "Valid" only for an intact signature by a trusted certificate; the
    signer's subject, "" for none). Raises when PowerShell can't be asked or its answer read."""
    script = ("$s = Get-AuthenticodeSignature -LiteralPath %s; @{status = [string]$s.Status; "
              "subject = [string]$s.SignerCertificate.Subject} | ConvertTo-Json -Compress" % _ps(path))
    p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                       encoding="utf-8", errors="replace", timeout=120, creationflags=_flags())
    found = json.loads(p.stdout)
    return str(found.get("status") or ""), str(found.get("subject") or "")


def _over_limit(e: urllib.error.HTTPError) -> bool:
    """GitHub's answer to an anonymous caller past its limit: 403 (or 429) with no requests left, or saying so. A
    private repository it answers with 404."""
    headers = e.headers or {}
    return e.code == 429 or str(headers.get("x-ratelimit-remaining") or "").strip() == "0" or \
        bool(headers.get("retry-after")) or "rate limit" in str(e.reason or "").lower()


def api(chan: str) -> str:
    """Where a channel's releases are listed."""
    return "https://api.github.com/repos/%s/releases?per_page=30" % REPOS.get(chan, REPOS["stable"])


def version(text: str) -> Tuple[int, ...]:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", str(text or ""))
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def channel() -> str:
    try:
        from . import _private_build  # noqa: F401  (only in the private build: release.yml writes it)
        return "private"
    except ImportError:
        return "stable"


def platform_key() -> str:
    return "win32" if sys.platform.startswith("win") else sys.platform


def installed_location() -> Optional[Path]:
    """Where the installer put Kelvin on this Windows account (None elsewhere, or if it was never installed)."""
    if not sys.platform.startswith("win"):
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INSTALL_KEY) as k:
            return Path(winreg.QueryValueEx(k, "InstallLocation")[0])
    except OSError:
        return None


def other_copy() -> Optional[str]:
    """If this Kelvin runs from somewhere else than the installed one (an unzipped copy, say), where that one is."""
    if not getattr(sys, "frozen", False):
        return None
    where = installed_location()
    here = Path(sys.executable).resolve().parent
    if where is None or not (where / "Kelvin.exe").exists():
        return None
    try:
        return None if where.resolve() == here else str(where)
    except OSError:
        return None


def pick(releases: List[Dict[str, Any]], chan: str, current: str, plat: str) -> Optional[Dict[str, Any]]:
    """The newest release on this channel that is newer than this Kelvin and has a file for this platform."""
    tag_re = TAGS[chan]
    asset_re = re.compile(ASSETS.get((chan, plat), r"^$"))
    best: Optional[Dict[str, Any]] = None
    for r in releases:
        m = tag_re.match(str(r.get("tag_name") or ""))
        if not m or r.get("draft") or (chan == "stable" and r.get("prerelease")):
            continue
        if version(m.group(1)) <= version(current):
            continue
        asset = next((a for a in r.get("assets") or [] if asset_re.match(str(a.get("name") or ""))), None)
        if asset is None and (plat == "win32" or chan == "private"):   # macOS: say it is out, link to it
            continue
        if best is None or version(m.group(1)) > version(best["version"]):
            best = {"version": m.group(1), "tag": r["tag_name"], "asset": asset, "url": r.get("html_url") or "",
                    "notes": str(r.get("body") or "")[:4000]}
    return best


def _flags() -> int:
    if not sys.platform.startswith("win"):
        return 0
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


# the quotes that end a PowerShell single-quoted string: the ASCII one, and the typographic ones (a folder named
# D’Angelo broke the update helper: a review of 2026-12-11)
_QUOTES = "'‘’‚‛"


def _ps(text: Any) -> str:
    """A PowerShell string literal (single quotes: nothing in it is expanded), each of its quotes doubled."""
    return "'" + "".join(c + c if c in _QUOTES else c for c in str(text)) + "'"


def tries(p: Dict[str, Any]) -> int:
    """How many times this downloaded update was tried (a pending.json from before tries were counted: once)."""
    try:
        return max(int(p.get("tries") or 0), 1 if p.get("tried") else 0)
    except (TypeError, ValueError):
        return 1 if p.get("tried") else 0


def log_lines(path: Path, most: int = 5) -> List[str]:
    """The lines of an installer's log that say what went wrong (TELLING), without their times: the ones naming the
    programs that used Kelvin's files first, then the last others, `most` in all."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    named, others = [], []
    for line in text.splitlines():
        line = re.sub(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?\s+", "", line.strip())
        if line and TELLING.search(line):
            (named if re.search(r"using (?:one of )?our files:", line, re.I) else others).append(line[:160])
    named = list(dict.fromkeys(named))[:2]
    room = max(0, most - len(named))
    return named + (others[len(others) - room:] if room else [])


def users_of(path: Path) -> List[int]:
    """The processes that have this file open or mapped (Windows' FileProcessIdsUsingFile, what its Restart Manager
    asks); [] when none, or where Kelvin can't tell."""
    if not sys.platform.startswith("win"):
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class IoStatus(ctypes.Structure):
            _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_size_t)]
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        nt = ctypes.WinDLL("ntdll")
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        nt.NtQueryInformationFile.argtypes = [wintypes.HANDLE, ctypes.POINTER(IoStatus), ctypes.c_void_p,
                                              ctypes.c_ulong, ctypes.c_int]
        nt.NtQueryInformationFile.restype = ctypes.c_long
        # FILE_READ_ATTRIBUTES, every sharing, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS (a folder too)
        handle = k32.CreateFileW(str(path), 0x80, 0x7, None, 3, 0x02000000, None)
        if not handle or handle == ctypes.c_void_p(-1).value:
            return []
        try:
            size = 4096
            for _ in range(5):
                buf = ctypes.create_string_buffer(size)
                status = nt.NtQueryInformationFile(handle, ctypes.byref(IoStatus()), buf, size, 47)
                status &= 0xFFFFFFFF
                if status in (0xC0000004, 0x80000005):   # too small: STATUS_INFO_LENGTH_MISMATCH, BUFFER_OVERFLOW
                    size *= 4
                    continue
                if status != 0:
                    return []
                count = ctypes.c_ulong.from_buffer(buf, 0).value
                ids = (ctypes.c_size_t * count).from_buffer(buf, ctypes.sizeof(ctypes.c_void_p))
                return sorted(int(x) for x in ids)
            return []
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return []


def _who(pid: int) -> str:
    """A process in words: its program's name and number, and "ended but stuck" for one that can't go."""
    try:
        from .portholders import _who as found
        who = found(pid)   # its program's name as Windows gives it (psutil or not), and whether it is stuck ending
        name, state = str(who.get("name") or ""), str(who.get("state") or "")
    except Exception:
        name, state = "", ""
    return "%s (process %d%s)" % (name or "a program", pid, ", ended but stuck in a driver" if state == "ending" else "")


def free_held(folder: Optional[Path]) -> Tuple[List[str], List[str]]:
    """The copies of Kelvin's files the installer moved aside (HELD_LIST, kelvin.iss) because a program still had them
    open or mapped, and copies moved aside by hand (*.held-*, in Kelvin's folder and its _internal): deleted where
    nothing holds them any more. Returns (deleted, still held: each with the programs that hold it)."""
    if folder is None or not folder.is_dir():
        return [], []
    listed = folder / HELD_LIST
    files: List[Path] = []
    try:   # each relative to Kelvin's folder, as the installer writes them (or a full path, as Kelvin keeps them)
        files = [folder / line.strip().lstrip("﻿") for line in
                 listed.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip().lstrip("﻿")]
    except OSError:
        pass
    for where in (folder, folder / "_internal"):
        try:
            files += [f for f in where.glob("*.held-*") if f.is_file()]
        except OSError:
            pass
    deleted, held, keep = [], [], []
    for f in dict.fromkeys(files):   # each once, in order
        if ".held-" not in f.name.lower():   # only a copy moved aside, never a file of Kelvin's a listed line names
            continue
        try:
            if not f.resolve().is_relative_to(folder.resolve()):   # only Kelvin's own folder's
                continue
        except (OSError, ValueError, AttributeError):
            continue
        if not f.exists():
            continue
        try:
            f.unlink()
            deleted.append(str(f))
        except OSError:
            users = [p for p in users_of(f) if p != os.getpid()]
            held.append("%s (held by %s)" % (f.name, ", ".join(_who(p) for p in users) if users else "a program"))
            keep.append(str(f))
    try:
        if keep:
            listed.write_text("".join(k + "\n" for k in keep), encoding="utf-8")
        elif listed.exists():
            listed.unlink()
    except OSError:
        pass
    if deleted:
        log.info("update: deleted %d file(s) the installer had moved aside, which nothing holds any more",
                 len(deleted))
    if held:
        log.warning("update: still held, so not deleted yet: %s", "; ".join(held))
    return deleted, held


class Updater:
    def __init__(self, home: Any, current: str = __version__, chan: Optional[str] = None,
                 plat: Optional[str] = None, gh: Optional[List[str]] = None,
                 fetch: Optional[Callable[[str], bytes]] = None,
                 verify: Optional[Callable[[Path], Tuple[str, str]]] = None):
        self.dir = Path(home) / "updates"
        self.current = current
        self.channel = chan or channel()
        self.repo = REPOS.get(self.channel, REPOS["stable"])
        self.platform = plat or platform_key()
        if gh is None:   # the GitHub CLI signed in here, looked for only when none is given
            found = shutil.which("gh")
            gh = [found] if found else []
        self.gh: List[str] = gh
        self._fetch = fetch or self._urlopen
        self._verify = verify or signature   # an installer's (status, signer): signature() asks Windows
        self.lock = threading.Lock()
        self.state: Dict[str, Any] = {"state": "idle", "current": current, "channel": self.channel}
        self.found: Optional[Dict[str, Any]] = None
        self.via = "web"
        self.failure = ""   # why the downloaded update didn't install when it was last tried (failed), shown with it

    # ------------------------------------------------------------------ asking GitHub

    @staticmethod
    def _urlopen(url: str) -> bytes:
        req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                   "User-Agent": "Kelvin/" + __version__})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read()

    def _gh(self, args: List[str], timeout: float = 600) -> str:
        if not self.gh:
            raise UpdateError("the Kelvin repository is private, and the GitHub CLI (gh) isn't installed here to "
                              "reach it")
        # gh writes UTF-8; read it as UTF-8 whatever the computer's locale (GBK, cp1252...), or release notes
        # with characters like "→" stop the check
        p = subprocess.run(self.gh + args, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout,
                           creationflags=_flags())
        if p.returncode != 0:
            raise UpdateError("the GitHub CLI could not reach the releases (is it signed in?): %s"
                              % (p.stderr.strip().splitlines() or ["no message"])[-1][:200])
        return p.stdout

    def releases(self) -> List[Dict[str, Any]]:
        url = api(self.channel)
        try:
            data = json.loads(self._fetch(url))
            self.via = "web"
        except urllib.error.HTTPError as e:
            if e.code not in (401, 403, 404, 429):
                raise UpdateError("GitHub answered %s" % e.code)
            try:   # a private repo, or past the anonymous limit (a 403 too: no private repo): gh, signed in
                data = json.loads(self._gh(["api", url.split("api.github.com/", 1)[1]], timeout=60))
            except UpdateError:
                if _over_limit(e):   # never "the repository is private": both are public
                    raise UpdateError(LIMITED)
                raise
            self.via = "gh"
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise UpdateError("could not reach GitHub: %s" % getattr(e, "reason", e))
        if not isinstance(data, list):
            raise UpdateError("GitHub gave an unexpected answer")
        return data

    # ------------------------------------------------------------------ the steps

    def _set(self, **state: Any) -> None:
        self.state = dict({"current": self.current, "channel": self.channel}, **state)
        if self.failure and state.get("state") in ("ready", "available"):
            self.state["failed"] = self.failure

    def check(self) -> Dict[str, Any]:
        self._set(state="checking")
        try:
            found = pick(self.releases(), self.channel, self.current, self.platform)
        except Exception as e:   # whatever goes wrong, the check reports it and the next one runs
            why = str(e) or type(e).__name__
            ready = self.pending()
            if ready:   # an update downloaded and checked before: still ready, and still says why it didn't take
                self._set(state="ready", latest=ready["version"], can_install=self.platform == "win32",
                          check_error=why, checked=time.time())
            else:
                self._set(state="error", error=why, checked=time.time())
            log.warning("update check failed: %s", why)
            return self.state
        self.found = found
        if found is None:
            self._set(state="up_to_date", checked=time.time())
            log.info("update check: Kelvin %s is the newest on the %s channel (via %s)", self.current, self.channel,
                     self.via)
        else:
            log.info("update check: Kelvin %s is out (via %s)", found["version"], self.via)
            ready = self.pending()
            self._set(state="ready" if ready and ready["version"] == found["version"] else "available",
                      latest=found["version"], url=found["url"], notes=found["notes"], checked=time.time(),
                      can_install=self.platform == "win32" and found["asset"] is not None)
        return self.state

    def download(self) -> Dict[str, Any]:
        """Fetch the found installer and keep it only if its SHA-256 is the one GitHub reports."""
        found = self.found
        if not found or not found.get("asset"):
            raise UpdateError("no update to download")
        asset = found["asset"]
        digest = str(asset.get("digest") or "")
        if not digest.startswith("sha256:"):
            raise UpdateError("GitHub gives no checksum for %s, so Kelvin won't install it" % asset["name"])
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / asset["name"]
        self._set(state="downloading", latest=found["version"], url=found["url"], notes=found["notes"])
        try:
            if self.via == "gh":
                self._gh(["release", "download", found["tag"], "--repo", self.repo, "--pattern", asset["name"],
                          "--dir", str(self.dir), "--clobber"])
            else:
                path.write_bytes(self._fetch(asset["browser_download_url"]))
            got = hashlib.sha256(path.read_bytes()).hexdigest()
        except Exception as e:
            self._set(state="error", error="the download failed: %s" % e, latest=found["version"], url=found["url"])
            log.warning(self.state["error"])
            raise UpdateError(self.state["error"])
        if got != digest.split(":", 1)[1].lower():
            path.unlink()
            self._set(state="error", error="the download did not match GitHub's checksum and was deleted",
                      latest=found["version"], url=found["url"])
            raise UpdateError(self.state["error"])
        why = self._unsigned(path)
        if why:
            path.unlink()
            self._set(state="error", error="the download was deleted, not installed: %s" % why,
                      latest=found["version"], url=found["url"])
            log.warning(self.state["error"])
            raise UpdateError(self.state["error"])
        (self.dir / "pending.json").write_text(json.dumps({"version": found["version"], "path": str(path),
                                                           "sha256": got, "tag": found["tag"]}), encoding="utf-8")
        self.failure = ""   # a new download: an earlier one's failure is not its
        self._set(state="ready", latest=found["version"], url=found["url"], notes=found["notes"],
                  can_install=self.platform == "win32")
        log.info("update: Kelvin %s downloaded and checked; it installs when Kelvin closes", found["version"])
        return self.state

    def pending(self) -> Optional[Dict[str, Any]]:
        """A downloaded, checked installer for a newer version, if there is one (checked again, its signature too: it
        is run next)."""
        try:
            p = json.loads((self.dir / "pending.json").read_text(encoding="utf-8"))
            path = Path(p["path"])
            if version(p["version"]) <= version(self.current) or not path.is_file():
                return None
            if hashlib.sha256(path.read_bytes()).hexdigest() != p["sha256"]:
                return None
            why = self._unsigned(path)
            if why:
                log.warning("the downloaded Kelvin %s is not installed: %s", p.get("version"), why)
                return None
            return p
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _unsigned(self, path: Path) -> str:
        """Why a Windows installer may not run, "" when it may: only one validly signed by Kelvin's publisher runs."""
        if self.platform != "win32":   # no installer runs elsewhere (macOS: a link to the release)
            return ""
        try:
            status, subject = self._verify(path)
        except Exception as e:   # no PowerShell, a timeout, an answer it can't read: not checked is not signed
            return "its signature could not be checked (%s)" % (str(e) or type(e).__name__)
        if status != "Valid":
            return "it is not validly signed (%s)" % (status or "no signature")
        if subject != PUBLISHER:
            return "it is signed by %s, not by Kelvin's publisher" % (subject or "nobody")
        return ""

    def mark_tried(self, p: Dict[str, Any]) -> None:
        p = dict(p, tried=time.time(), tries=tries(p) + 1)
        (self.dir / "pending.json").write_text(json.dumps(p), encoding="utf-8")

    def may_try(self, p: Dict[str, Any]) -> bool:
        """Whether Kelvin closing may try this install again by itself (MAX_TRIES in all)."""
        return tries(p) < MAX_TRIES

    def failed(self, p: Dict[str, Any], mode: str = "auto") -> str:
        """A downloaded update that was tried and didn't take (this Kelvin is still older): why, in words (the
        installer's exit code and log), said in the log and in the update's state, with what happens next as the
        update setting says (mode: automatic updates try again as Kelvin closes). "" when it wasn't tried."""
        if not p.get("tried"):
            return ""
        why = self.why_not(p["version"])
        n = tries(p)
        text = "Kelvin %s didn't install when Kelvin closed%s: %s" % (
            p["version"], "" if n <= 1 else " (%d tries)" % n, why)
        text += ("; Kelvin tries again when it closes" if n < MAX_TRIES and mode == "auto" else
                 "; Restart to update tries again, or close Kelvin and run %s" % p.get("path", "the installer"))
        log.warning("update: %s", text)
        self.failure = text
        if self.state.get("state") in ("idle", "ready", "available"):   # it is downloaded and checked: ready
            self._set(**dict({k: v for k, v in self.state.items() if k not in ("current", "channel", "failed")},
                             state="ready", latest=p["version"], can_install=self.platform == "win32"))
        return text

    def why_not(self, ver: str) -> str:
        """What the installer of this version said as it ended: its exit code (install-X.Y.Z.json, written by the
        helper that ran it) and the telling lines of its log (install-X.Y.Z.log)."""
        said = []
        try:
            done = json.loads((self.dir / ("install-%s.json" % ver)).read_text(encoding="utf-8-sig"))
            code = int(done.get("code"))
            if code != 0:
                said.append(EXIT_CODES.get(code, "the installer ended with code %d" % code))
            if done.get("error"):
                said.append(str(done["error"])[:200])
        except (OSError, ValueError, TypeError, AttributeError):
            said.append("the installer left no word of how it ended")
        lines = log_lines(self.dir / ("install-%s.log" % ver))
        if lines:
            said.append("its log: " + " / ".join(lines))
        return "; ".join(said)

    def clean(self) -> None:
        """After an update: the installers of this or older versions go, and so do their logs, but this version's."""
        try:
            for f in self.dir.glob("Kelvin-Setup-*.exe"):
                if version(f.name) <= version(self.current):
                    f.unlink()
            for f in list(self.dir.glob("install-*.log")) + list(self.dir.glob("install-*.json")):
                if version(f.name) < version(self.current):
                    f.unlink()
            p = json.loads((self.dir / "pending.json").read_text(encoding="utf-8"))
            if version(p.get("version")) <= version(self.current):
                (self.dir / "pending.json").unlink()
        except (OSError, ValueError):
            pass

    def run_once(self, mode: str) -> Dict[str, Any]:
        """One round: look, and in automatic mode also download what was found."""
        with self.lock:
            state = self.check()
            if mode == "auto" and state["state"] == "available" and state.get("can_install"):
                try:
                    self.download()
                except UpdateError:
                    pass
            return self.state

    def install(self, wait_pid: int, relaunch: bool, spawn: Optional[Callable[[List[str]], Any]] = None,
                app: Optional[str] = "") -> List[str]:
        """Run the checked installer once Kelvin (wait_pid) has closed: silently, into the installed folder, its log
        kept (install-X.Y.Z.log) and how it ended (install-X.Y.Z.json: its exit code), then start Kelvin again if
        asked: the installer does that when it installed, the helper when it didn't (app: Kelvin.exe, this one when
        Kelvin is the packaged app; None: not). Returns the command it started."""
        p = self.pending()
        if p is None or self.platform != "win32":
            raise UpdateError("no checked update is ready to install")
        self.mark_tried(p)
        ver = str(p["version"])
        logfile, result = self.dir / ("install-%s.log" % ver), self.dir / ("install-%s.json" % ver)
        for f in (logfile, result):   # this try's, not an earlier one's
            try:
                f.unlink()
            except OSError:
                pass
        if app == "":
            app = sys.executable if getattr(sys, "frozen", False) else None
        args = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", '/LOG="%s"' % logfile] + \
            (["/RELAUNCH=1"] if relaunch else [])
        again = ("if ($code -ne 0) { Start-Process -FilePath (Join-Path $env:WINDIR 'explorer.exe') -ArgumentList %s }"
                 % _ps('"%s"' % app)) if relaunch and app else ""
        # Kelvin's own helpers (its PICam helper, Kelvin.exe --bridge) end soon after it: waited for, HELPERS_S at
        # most, so that the installer moves aside only what a program that can't end still holds (kelvin.iss)
        helpers = ("$dir = %s; $until = (Get-Date).AddSeconds(%d); while ((Get-Process -ErrorAction SilentlyContinue "
                   "| Where-Object { $_.Path -and $_.Path.StartsWith($dir, [StringComparison]::OrdinalIgnoreCase) }) "
                   "-and (Get-Date) -lt $until) { Start-Sleep -Milliseconds 500 }; "
                   % (_ps(os.path.dirname(app) + os.sep), HELPERS_S)) if app else ""
        # the installer's exit code is read through a handle kept from its start ($p.Handle), as PowerShell 5 gives
        # none otherwise
        script = ("Wait-Process -Id %d -Timeout 900 -ErrorAction SilentlyContinue; %s$code = -1; $err = ''; "
                  "try { $p = Start-Process -FilePath %s -ArgumentList %s -PassThru; $null = $p.Handle; "
                  "$p.WaitForExit(); $code = $p.ExitCode } catch { $code = -2; $err = $_.Exception.Message }; "
                  "@{ version = %s; code = $code; error = $err; at = (Get-Date).ToString('o') } | ConvertTo-Json "
                  "-Compress | Set-Content -LiteralPath %s -Encoding UTF8; %s"
                  % (int(wait_pid), helpers, _ps(p["path"]), ",".join(_ps(a) for a in args), _ps(ver), _ps(result),
                     again))
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script]
        if spawn is not None:
            spawn(cmd)
        else:
            # CREATE_NEW_PROCESS_GROUP and a hidden console of its own, so it outlives Kelvin. Not DETACHED_PROCESS:
            # a PowerShell without a console exits as if all went well but never starts the installer (0.3.8, 0.3.9)
            flags = 0x00000200 | _flags()
            subprocess.Popen(cmd, creationflags=flags, close_fds=True)
        self._set(state="installing", latest=p["version"])
        return cmd


def view(updater: Optional[Updater], mode: str) -> Dict[str, Any]:
    if updater is None:
        return {"state": "unsupported", "current": __version__, "mode": mode,
                "why": "updates come from git when Kelvin runs from source"}
    return dict(updater.state, mode=mode, other_copy=other_copy())
