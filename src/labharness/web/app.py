"""The Kelvin portal: a chat web app (like the Claude or ChatGPT website) wired to the lab.

    python -m labharness.web            # the lab set up in ~/Kelvin (lab.yaml), at http://127.0.0.1:8770
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
import hmac
import itertools
import json
import logging
import math
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketClose

from .._version import __version__
from ..accounts import Accounts, NoOwnerPin, RoleRefused, cipher_for, has_legacy
from ..configversions import widens as config_widens
from .. import central, edition
from ..homeboard import FILE as HOME_FILE, HomeBoard
from ..agent.approval import WebApprover
from ..agent.runtime import (SETUP_STEPS, WHOSE, KeptAlready, LabBusy, LabRuntime, Underway, Viewer, not_shown,
                             writable_folder)
from ..agent.server import build_server
from ..agent import wiring
from ..adapters import AdapterError
from ..autosetup import AutoSetup, log as setup_log, reviewed as mark_reviewed
from ..cards import plot_points, trace_x
from .. import autocard
from .. import contribute
from .. import profiles
from ..collection import Collection
from ..discovery import (add_to_config, config_change_words, instrument_key, listed as config_lists, merge_added,
                         set_limits)
from ..labconfig import ConfigError, load_lab_config, same_setup
from .. import carddraft
from .. import protection
from .. import rundata
from .. import workbench
from ..teamchat import TeamChat, TeamChatError
from ..homelab import build_lab, builtin_ids, collection_ids, kelvin_ids, lab_registry, open_home_lab
from .agent import Busy, ChatAgent, runs_in, typed_stop
from . import browse, labops, review, rules as rulebook
from .chatgpt import SignIn, SignInError
from . import notices as person_notices
from .hubsync import SYNC_EVERY as HUB_EVERY, HubLink, terms_of
from .relay import RelayLink
from .remote import (API as PHONE_API, Remote, addresses, allow_through_firewall, allowed, firewall_state,
                     remote_host_ok)
from .providers.base import Provider, sees_images
from .settings import ENV as OWN_KEYS, Settings, default_model
from .shells import MAX_INPUT as SHELL_INPUT, ShellRefused, Shells
from .store import ChatStore

log = logging.getLogger("kelvin")   # the desktop app writes this to ~/Kelvin/kelvin.log

STATIC = Path(__file__).parent / "static"
# the page's own files: its script and style (app.*), and the parts kept apart from them: Home (home.*), the sequence
# (seq.*) and the first start (welcome.*)
STATIC_FILES = ("app.js", "app.css", "home.js", "home.css", "seq.js", "seq.css", "welcome.js", "welcome.css",
                "kelvin.svg")
# the Terminal's shells draw with xterm.js 6.0.0 and @xterm/addon-fit 0.11.0, as released on the npm registry, kept here
# with their licences: the page loads them from this computer, never a CDN, as the app works offline
VENDOR = STATIC / "vendor" / "xterm"
VENDOR_FILES = ("xterm.js", "xterm.css", "addon-fit.js")
# a shell's WebSocket (/api/shell): the page offers SHELL_PROTOCOL and the access key as a second subprotocol, hex after
# KEY_PROTOCOL (a browser's WebSocket takes no header of the page's own, and the key in the address could be logged)
SHELL_PROTOCOL = "kelvin.shell"
KEY_PROTOCOL = "kelvin.key."
SHELL_WINDOW = 1 << 20   # a shell's output on its way to the page at once (UTF-16 units), until the page says it wrote it
LOCK_POLL_S = 0.5        # how often a shell's socket looks whether Claude has started or stopped working the screen
TRACE_POINTS = 400
ATTACH_MAX = 40 * 2 ** 20   # a photo (the portal shrinks it first), a PDF or a data file
TEXT_TAIL = 256 * 1024      # of a script run's own text files, the last part a person reads (X-Kelvin-Cut: the whole)
# what works while nobody is signed in: signing in, a new account, and stopping whatever runs
SIGNED_OUT = {"/api/session", "/api/session/reset", "/api/session/hub", "/api/accounts", "/api/accounts/remove",
              "/api/stop", "/api/runs/stop", "/api/app/show"}
# sharing work with the Kelvin hub (hubsync.py): over each person's Kelvin account sign-in, off unless they switch it on
# (Settings -> Account), once they agreed to the hub's terms. False: Kelvin shares nothing and shows nothing of it
HUB_SHARING = True
# Claude Code bridge: while Claude works the screen, this computer's browser only reads and stops, so its clicks never
# answer for a person (an approval, a rollback, Hands on the sample, a sample's protection, a project's rules, a PIN).
# What passes: what only makes the lab safer (Stop, Bring to safe, an alarm's Got it, the restart card's safe: its
# route keeps the card's dismiss locked) and what only reads, though sent as a POST (the Analysis pane's working out,
# its subagent's and its CSV; keeping a fit writes, so it waits)
WHILE_OPERATING = ("/api/stop", "/api/runs/stop", "/api/safe", "/api/incident", "/api/analysis", "/api/analysis/auto",
                   "/api/analysis/csv", "/api/app/show")
ACK_WHILE_OPERATING = re.compile(r"^/api/alarms/[^/]+/ack$")
# the client API (labharness.client): what a person's own Python may ask with the client key, as that person, through
# the same runtime and gate as the portal's buttons. Never a card's answer, auto mode, the owner's PIN, Hands on the
# sample, a setting, a limit, an instrument's set-up or the Terminal: those stay a person's in the portal (Q211/Y082)
CLIENT_PATHS = (("GET", r"^/api/state$"), ("GET", r"^/api/queue$"), ("POST", r"^/api/queue$"),
                ("GET", r"^/api/runs$"), ("GET", r"^/api/runs/[^/]+$"), ("GET", r"^/api/runs/[^/]+/export$"),
                ("GET", r"^/api/live$"), ("GET", r"^/api/later/[^/]+$"), ("POST", r"^/api/runs/stop$"),
                ("POST", r"^/api/stop$"), ("GET", r"^/api/tools$"), ("POST", r"^/api/tools/[^/]+$"))
# what the client API may do to the queue (POST /api/queue): add, start, Run, pause, keep and load; never an edit of
# another's item behind the person's back
CLIENT_QUEUE_OPS = ("add", "start", "run", "pause", "save", "load")
OPERATING = ("Claude is operating this computer, so everything in Kelvin but Stop, Bring to safe and reading is locked "
             "until it finishes. Press Stop to end it.")
COLLECTION_EVERY = 12 * 3600   # how often Kelvin looks for a newer instrument collection while it is on
CLOSE_INSTRUMENTS_S = 10.0   # how long the instruments may take to close as Kelvin quits
SOON_S = 5.0   # a person's action that waits longer (for an approval card) is answered at once, its end later
LATER_KEEP_S = 600   # how long such an action's answer is kept after it ends, for the page to fetch (/api/later)
OFFER_S = 900.0   # how long a card's preview for the collection (Send to the collection) waits for the person's go


def and_list(names: Iterable[Any]) -> str:
    """Names in words: "smu", "smu and tc", "smu, tc and li"."""
    names = [str(n) for n in names]
    return "" if not names else names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def make_providers(settings: Settings, signin: Optional[SignIn] = None) -> Dict[str, Provider]:
    """The model connections: the Kelvin hub's for a person signed in with their Kelvin account (hubmodels.py), a
    model server on this computer, the ChatGPT plan; and in Kelvin from source (edition.own_keys) the person's own
    keys and other model services too."""
    from .. import edition
    from .hubmodels import hub_providers
    from .providers.anthropic_provider import AnthropicProvider
    from .providers.gemini_provider import GeminiProvider
    from .providers.openai_provider import OpenAIProvider

    own = edition.own_keys()
    providers: Dict[str, Provider] = {
        "anthropic": AnthropicProvider(settings.get("anthropic_api_key")),
        "openai": OpenAIProvider("openai", "GPT", settings.get("openai_api_key")),
        "gemini": GeminiProvider(settings.get("gemini_api_key")),
    } if own else {}
    from .vision import Vision

    def hub() -> Optional[Tuple[str, str]]:   # the hub, for a person signed in there: its models, its picture list
        token, address = settings.get("account_token"), settings.account_hub or central.DEFAULT_HUB
        return (address, token) if token and address else None
    vision = Vision(Path(settings.path).parent if settings.path else None, hub)
    providers.update(hub_providers(hub(), vision))
    if settings.get("local_base_url"):
        models = [m.strip() for m in (settings.get("local_models") or "").split(",")]
        providers["local"] = OpenAIProvider("local", "Local", settings.get("local_api_key"),
                                            base_url=settings.get("local_base_url"), models=models, vision=vision)
    from .services import PRESETS
    for s in settings.services if own else []:   # OpenRouter, OpenCode, DeepSeek... each under its own name
        p = PRESETS.get(s.get("preset", "custom"), PRESETS["custom"])
        providers[s["id"]] = OpenAIProvider(
            s["id"], s["name"], settings.service_key(s), base_url=s["base_url"],
            models=[m.strip() for m in (s.get("models") or "").split(",")], models_url=p.get("models_url"),
            exclude=p.get("exclude", ()), tools_only=p.get("tools_only", False), headers=p.get("headers"),
            preset=s.get("preset", "custom"), pictures=s.get("pictures", ""), vision=vision)
    if signin is not None and signin.status()["plan"]:   # ChatGPT models on the user's ChatGPT plan
        from .providers.chatgpt_provider import ChatGPTProvider
        providers["chatgpt"] = ChatGPTProvider(signin)
    from .. import claudecode   # Claude Code bridge (temporary): the person's own Claude Code, if they want it
    if claudecode.enabled() and settings.get("claude_code") != "off":
        cli = claudecode.find_cli(settings.get("claude_code_path") or "")
        if cli:
            from .providers.claudecode_provider import ClaudeCodeProvider
            providers["claudecode"] = ClaudeCodeProvider(claudecode.command(cli),
                                                         claudecode.workdir(Path(settings.path).parent))
    return providers


def open_url(url: str) -> None:
    """Open a page in the user's own browser (OpenAI's sign-in page)."""
    webbrowser.open(url)


def _page(title: str, text: str) -> str:
    from html import escape
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            'content="width=device-width, initial-scale=1"><title>Kelvin</title><style>body{font:16px/1.5 system-ui,'
            'sans-serif;max-width:34rem;margin:15vh auto;padding:0 1rem;color:#1f2328}h1{font-size:1.4rem}</style>'
            '</head><body><h1>%s</h1><p>%s</p></body></html>' % (escape(title), escape(text)))


def socket_key(scope: Dict[str, Any]) -> str:
    """The access key a WebSocket's page offered among its subprotocols (KEY_PROTOCOL, then the key in hex); ""
    without one."""
    for offered in scope.get("subprotocols") or []:
        if str(offered).startswith(KEY_PROTOCOL):
            try:
                return bytes.fromhex(str(offered)[len(KEY_PROTOCOL):]).decode("utf-8")
            except ValueError:
                return ""
    return ""


def socket_refused(scope: Dict[str, Any], key: str, hosts: Iterable[str], network_port: Optional[int],
                   signed_in: Optional[Callable[[], bool]]) -> Optional[str]:
    """Why a WebSocket may not open here (None: it may). Only Kelvin's own page on this computer opens one (the
    Terminal's shells): on 127.0.0.1 with the page's own Host, from the page's own Origin (which a browser always
    sends, so another web site's page can't pass for it), with the access key, and someone signed in where people
    sign in. Never on the network listener, whatever it is sent: phones use the API, and the Kelvin hub's relay only
    ever makes HTTP requests."""
    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
    hosts = set(hosts)
    origin = headers.get("origin") or ""
    if network_port is not None and (scope.get("server") or (None, None))[1] == network_port:
        return "The Terminal works only on the Kelvin computer's own screen."
    if headers.get("host") not in hosts:
        return "bad host"
    if not origin or origin.split("://", 1)[-1] not in hosts:
        return "bad origin"
    if not hmac.compare_digest(socket_key(scope).encode("utf-8"), key.encode("utf-8")):
        return "missing or wrong access key"
    if signed_in is not None and not signed_in():
        return "Sign in to Kelvin first."
    return None


class Guard:
    """On 127.0.0.1, only this machine's browser holding the access key may use the API. On the network listener
    (phone access, see remote.py) only phones with their own token may, each within its role; the access key never
    works there. A WebSocket (the Terminal's shells) opens only for this computer's own page (socket_refused): never on
    the network listener."""

    def __init__(self, app: Any, token: str, hosts: Iterable[str], remote: Optional[Remote] = None,
                 signed_in: Optional[Callable[[], bool]] = None,
                 paired_with: Optional[Callable[[str], Optional[str]]] = None,
                 operating: Optional[Callable[[], Optional[str]]] = None,
                 client: Optional[Callable[[], str]] = None):
        self.app = app
        self.token = token
        self.client = client             # the client API's key (Settings.client_key): CLIENT_PATHS only
        self.hosts = set(hosts)
        self.remote = remote
        self.signed_in = signed_in       # with accounts: is someone signed in? (else the API waits for them)
        self.paired_with = paired_with   # with accounts: whose phone a token is, when it isn't the signed-in person's
        self.operating = operating       # Claude Code bridge: the task Claude is doing on the screen, if any

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
            origin = headers.get("origin")
            path, method = scope["path"], scope.get("method", "GET")
            problem = None
            port = self.remote.port if self.remote else None
            if port is not None and (scope.get("server") or (None, None))[1] == port:   # from the network
                host = headers.get("host", "")
                device = None
                if not remote_host_ok(host):
                    problem = (403, "bad host")
                elif origin and origin.split("://", 1)[-1] != host:
                    problem = (403, "bad origin")
                elif path == "/auth/callback":
                    problem = (403, "sign in from the Kelvin computer")
                elif path.startswith("/api/") and self.signed_in is not None and not self.signed_in():
                    problem = (401, "Nobody is signed in to Kelvin on its computer now.", {"signin": True})
                elif path.startswith("/api/"):
                    token = headers.get("x-kelvin-token", "")
                    device = self.remote.device_for(token)
                    owner = self.paired_with(token) if device is None and self.paired_with else None
                    if owner:   # a person's phone works while they are signed in; its token stays meanwhile
                        problem = (401, "This phone is %s's; it works while %s is signed in on the Kelvin computer."
                                   % (owner, owner), {"signin": True})
                    elif device is None:
                        problem = (401, "Kelvin doesn't know this phone, or it was removed. Sign in to the Kelvin app "
                                        "with your Kelvin account.")
                    elif not allowed(device["role"], method, path):
                        problem = (403, "A %s device cannot do that. Use the Kelvin computer." % device["role"])
                scope["kelvin"] = {"role": device["role"] if device else None, "device": device}
            elif headers.get("x-kelvin-client") and self.client is not None and path.startswith("/api/"):
                problem = self._client_problem(headers, path, method)   # a person's own Python (labharness.client)
                # an agent through it (kelvin-mcp beside the app: X-Kelvin-Agent) is no person: its work is the agent's
                scope["kelvin"] = {"role": "client", "device": None, "agent": bool(headers.get("x-kelvin-agent"))}
            else:
                if headers.get("host") not in self.hosts:
                    problem = (403, "bad host")
                elif origin and origin.split("://", 1)[-1] not in self.hosts:
                    problem = (403, "bad origin")
                elif path.startswith("/api/") and not hmac.compare_digest(headers.get("x-kelvin-token", ""), self.token):
                    problem = (401, "missing or wrong access key")
                elif (path.startswith("/api/") and path not in SIGNED_OUT and self.signed_in is not None
                      and not self.signed_in()):
                    problem = (401, "Sign in to Kelvin first.", {"signin": True})
                elif (method not in ("GET", "HEAD") and path not in WHILE_OPERATING
                      and not ACK_WHILE_OPERATING.match(path) and self.operating is not None and self.operating()):
                    problem = (423, OPERATING)
                scope["kelvin"] = {"role": "owner", "device": None}
            if problem:
                body = dict(problem[2] if len(problem) > 2 else {}, error=problem[1])
                await JSONResponse(body, status_code=problem[0])(scope, receive, send)
                return
        elif scope["type"] == "websocket":
            why = socket_refused(scope, self.token, self.hosts, self.remote.port if self.remote else None,
                                 self.signed_in)
            if why:   # refused before it opens: the browser sees the handshake fail
                await WebSocketClose(code=1008, reason=why)(scope, receive, send)
                return
            scope["kelvin"] = {"role": "owner", "device": None}
        await self.app(scope, receive, send)

    def _client_problem(self, headers: Dict[str, str], path: str, method: str) -> Optional[Tuple[Any, ...]]:
        """A request of the client API (a person's own Python on this computer, labharness.client): on this
        computer's own address, from a program (no web page's Origin), with the client key, to what CLIENT_PATHS
        lists (never an approval, auto mode, a PIN, Hands on, a setting, a limit or the Terminal), while someone is
        signed in. None when it may go ahead."""
        if headers.get("host") not in self.hosts:
            return (403, "bad host")
        if headers.get("origin"):   # a page holding the client key: never a page's to use
            return (403, "the client key is for a program on this computer, not a web page")
        if not hmac.compare_digest(headers.get("x-kelvin-client", ""), self.client() or ""):
            return (401, "wrong client key: labharness.client reads it from Kelvin's settings on this computer")
        if not any(method == m and re.match(p, path) for m, p in CLIENT_PATHS):
            return (403, "not part of the client API (%s %s): approvals, auto mode, the owner's PIN, Hands on the "
                         "sample, settings and limits are a person's, in the portal" % (method, path))
        if self.signed_in is not None and not self.signed_in():
            return (401, "Sign in to Kelvin first: the client acts for the person signed in.", {"signin": True})
        if method not in ("GET", "HEAD") and path not in WHILE_OPERATING and self.operating is not None \
                and self.operating():
            return (423, OPERATING)
        return None


def role_of(request: Request) -> str:
    return (request.scope.get("kelvin") or {}).get("role") or "owner"


def person(request: Request) -> str:
    """Who a person's request is from, as the lab's record names them: the Kelvin computer, a phone, or their own
    Python through the client API."""
    device = (request.scope.get("kelvin") or {}).get("device")
    if role_of(request) == "client":   # kelvin-mcp beside the app asks as the agent it is, its cards the person's
        return "agent" if (request.scope.get("kelvin") or {}).get("agent") else "human (python)"
    return "human (phone %s)" % device.get("name") if device else "human (portal)"


def channel(request: Request) -> Tuple[str, Optional[str]]:
    """Where a person's request comes from: ("portal", None), ("phone", the phone's name) or ("python", None)."""
    device = (request.scope.get("kelvin") or {}).get("device")
    if role_of(request) == "client":
        return ("python", None)
    return ("phone", str(device.get("name") or "")) if device else ("portal", None)


STOPPED = ("Stopped: Kelvin's answer, the ramp or run in progress (a run's safe-stop steps run) and the queue; open "
           "approvals were declined.")
# when the stopped work hasn't ended within a moment (runtime.still_after_stop): said as it is, never "Stopped"
NOT_YET = ("Stop sent, but the work hasn't ended yet: it waits for %s. It ends as soon as that does; a GPIB bus that "
           "hangs: Clear the bus in its alarm; if it never ends, restart Kelvin. Open approvals were declined.")


# a chat's folder is the one its file tools read and write in: a phone doesn't name folders on this computer, as for the
# data folder and a backup's (its read_file would then read that folder for the phone)
PHONE_FOLDER = "Choose a chat's folder from a browser on the Kelvin computer."

STATE_WAIT_S = 15.0   # how long a Lab panel poll waits for the look under way, then answers with the last one
STAMP_WAIT_S = 0.5    # how long a poll waits for a file's stamp (Home's, the chats'), then sends the last one


async def side_thread(fn: Callable[..., Any], *args: Any) -> Any:
    """As own_thread, on a daemon thread: a read or a change that need not finish before Kelvin exits (a stamp, a queue
    edit), so one stuck on a stalled share never holds Kelvin's quitting."""
    return await own_thread(fn, *args, daemon=True)


async def own_thread(fn: Callable[..., Any], *args: Any, daemon: bool = False) -> Any:
    """fn(*args) on a thread started for it alone, with this request's context (who asks), awaited: what only makes
    the lab safer (Stop, Bring to safe, the incident card's safe) never waits behind other work for one of the
    server's shared threads, nor behind another of its kind (a Stop waited 9 s behind twelve LabVIEW folders being
    read). It finishes before Kelvin exits, as the shared threads' work does."""
    loop = asyncio.get_running_loop()
    done = loop.create_future()
    context = contextvars.copy_context()

    def settle(result: Any, error: Optional[BaseException]) -> None:
        if done.cancelled():
            return
        if error is not None:
            done.set_exception(error)
        else:
            done.set_result(result)

    def work() -> None:
        try:
            result, error = context.run(fn, *args), None
        except BaseException as e:   # said to the request, as asyncio.to_thread says it
            result, error = None, e
        try:
            loop.call_soon_threadsafe(settle, result, error)
        except RuntimeError:   # the server stopped meanwhile: the work is done all the same
            pass
    threading.Thread(target=work, name="kelvin-portal-aside" if daemon else "kelvin-safe", daemon=daemon).start()
    return await done


SUMMARY_SYSTEM = ("You write the opening of a physics project's master report: two or three short paragraphs "
                  "saying what the project is about, what has been measured on which samples, what was found "
                  "(with the numbers given), and what comes next. Use only the facts given; never invent results "
                  "or references. Plain prose, no headings, no lists.")


def shown(message: Dict[str, Any]) -> Dict[str, Any]:
    """A chat message as the browser and phones get it: without the provider's own state, and Kelvin continuing a
    chat by itself in words for people (its text is for the model)."""
    out = {k: v for k, v in message.items() if k != "raw"}
    if isinstance(out.get("wake"), str) and out["wake"]:
        out["text"] = "Kelvin continued this chat: " + out["wake"]
    return out


def unseen_pictures(provider: Provider, model: str, attached: List[Dict[str, Any]]) -> Optional[str]:
    """What to tell a person who sends pictures to a model that can't see them (vision.py): said as they send
    them, not learnt from an answer about a picture the model never saw."""
    names = [str(a.get("name") or "the picture") for a in attached if str(a.get("mime") or "").startswith("image/")]
    if not names or sees_images(provider, model):
        return None
    return ("The model can't see pictures through %s: it gets only the name of %s. To have a model look at %s, pick "
            "one that sees pictures (such as Claude, GPT or Gemini with an API key)."
            % (provider.label, ", ".join(names), "it" if len(names) == 1 else "them"))


def text_tail(path: Path, most: int) -> Tuple[bytes, int]:
    """A text file's last `most` bytes at most, from the start of a line (else of a whole character), and its whole
    size: a long output reads from where it ends, as a person looks at it."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        total = f.tell()
        start = max(0, total - most)
        f.seek(start)
        data = f.read(most)
    if start:
        cut = data.find(b"\n", 0, 4096)
        if cut >= 0:
            data = data[cut + 1:]
        else:   # no line end near: from a character's start, never inside one
            k = 0
            while k < min(len(data), 4) and (data[k] & 0xC0) == 0x80:
                k += 1
            data = data[k:]
    return data, total


def open_path(path: Path) -> None:
    """Open a file with the program the user has for it."""
    if sys.platform.startswith("win"):
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def create_app(runtime: LabRuntime, settings: Settings, store: ChatStore, *,
               hosts: Iterable[str] = ("127.0.0.1:8770", "localhost:8770"),
               providers: Optional[Dict[str, Provider]] = None, on_quit: Optional[Any] = None,
               auto_setup: bool = False, accounts: Optional[Accounts] = None, updater: Any = None,
               on_exit: Optional[Any] = None, sync_collection: bool = False, on_show: Optional[Any] = None) -> Any:
    """accounts: people sign in, each to their own settings, keys, chats, data folder and record (accounts.py).
    Without it, one person uses Kelvin, as before accounts. updater: keeps an installed Kelvin up to date
    (updater.py); on_exit closes the app (the desktop window), so an update can install. sync_collection: keep the
    instrument collection up to date from GitHub while it is switched on (collection.py); without it, Kelvin only
    reads the copy it has."""
    signin = SignIn(Path(settings.path).parent)   # Sign in with ChatGPT (chatgpt.json next to the settings)
    # the Kelvin hub: what the person signed in with a Kelvin account shares there (their sign-in: hub_account, below)
    hub = HubLink(settings, store, lambda: runtime.data_dir, lambda: hub_account())
    agent = ChatAgent(runtime, store, build_server(runtime), providers or make_providers(settings, signin), settings)
    runtime.project_info = agent.project_info            # reports: names, devices, notes, reading lists
    runtime.project_chat_runs = agent.project_chat_runs
    runtime.project_ids = lambda: [None] + [p["id"] for p in store.projects()]
    remote = Remote(settings)
    guard: Any = None
    # the Terminal's shells (shells.py): the person's own, past the safety gate; each opened and closed is in the record
    # of whoever is signed in then (a sign-out ends them first, below)
    shells = Shells(lambda type_, **fields: runtime.gate.log.write(type_, **fields))
    lab_file = Path(settings.path).parent / "lab.yaml"   # the user's own lab, next to their settings
    home = lab_file.parent
    # as kelvin-mcp, the tests and the persona harness are (wiring.py): the lab's cards, experiments, LabVIEW map and
    # memory, the owner's PIN, the roles, the accounts (an operator confirms a trainee's yes with their password) and
    # the sample in the setup, whoever mounted it; and as the tests and the harness are, the lab config it keeps (each
    # instrument's folder, every version of the config). The watches start with the server (lifespan)
    wiring.wire(runtime, home, accounts, home / "cards", keeps_config=True)
    runtime.home_board = HomeBoard(lambda: runtime.data_dir / HOME_FILE)   # each person's Home, beside their queue

    def queue_now() -> Dict[str, Any]:
        """The queue as it is this instant, in the few words a Stop's notice needs: nothing read, no lock taken, so a
        Stop never waits for it (it answers at once whatever the server's threads are doing)."""
        q = runtime.queue
        return {"state": q.state, "items": [dict(i.whose(), id=i.id, name=i.name, kind=i.kind, status=i.status)
                                            for i in list(q.items)]}

    def work_named(text: str, items: Any) -> List[Dict[str, Any]]:
        """Whose work the blocks a notice's line names are (WHOSE marks), so only the chats that may see it hear it."""
        return [{k: i.get(k) for k in WHOSE} for i in items or [] if isinstance(i, dict) and i.get("name")
                and str(i["name"]) in text]

    def home_work(blocks: Any) -> List[Dict[str, Any]]:
        """Whose work Home's blocks are: the chats that put them there (their project, marks and rules)."""
        out = []
        for b in blocks or []:
            try:
                whose = agent._attribution(store.load(b["chat"])) if b.get("chat") else None
            except (KeyError, OSError, ValueError):
                continue
            if whose:
                out.append({k: whose.get(k) for k in WHOSE})
        return out

    def tell_later(said: Any, items: Any = ()) -> None:
        """A Stop's notice, told on a thread of its own once the Stop is done (notices.py): the chats it concerns."""
        if said:
            threading.Thread(target=agent.notices.tell, args=(said[0], said[1], "sequence", said[2],
                                                              work_named(said[0], items)),
                             daemon=True, name="kelvin-notice").start()

    def failed_heard(item: Any, message: str) -> None:
        """An item of the sequence failed: the chat that queued it and the one that started the sequence hear of it
        (urgent: with the person's switch on, they answer at once)."""
        n = next((k for k, i in enumerate(runtime.queue.items, 1) if i.id == item.id), "?")
        agent.notices.tell("#%s %s failed: %s." % (n, item.name, str(message).split("\n")[0][:200]),
                           [item.chat, runtime.queue_started_by], "sequence", urgent=True, whose=[item.whose()])
    runtime.queue_heard = failed_heard
    team = TeamChat(home)                                 # the lab's team chat, everyone's (teamchat.py)
    runtime.scripts_folders = lambda: settings.lab_scripts or []   # run_script runs only the scripts in them
    runtime.scripts_python = lambda: settings.lab_scripts_python
    # add_scripts_folder, once a person said yes on its card; each way in checks by one rule, with Kelvin's own folders
    runtime.keep_scripts_folder = lambda folder: settings.add_lab_scripts(folder, own=runtime.kelvin_folders())
    from .. import envs
    envs.set_home(home)          # the instrument environments Kelvin installs makers' packages into (envs.py)
    envs.cleanup()               # environments removed while their files were in use
    envs.attach(envs.DRIVERS)    # the built-in drivers import their makers' packages from there
    runtime.keep_hands(settings.hands_on())               # a hands-on lock stays on across restarts
    runtime.hands_saved = settings.set_hands_on           # with what it set to safe, once that is done
    collection = Collection(home)                       # the instrument collection's copy: ~/Kelvin/collection
    collection.notify = lambda title, text: runtime.notifier("setup", title, text)   # an update failing is said

    def collection_on() -> Optional[Collection]:
        """The instrument collection while it is switched on in Settings (it is, unless switched off)."""
        return collection if settings.get("collection") != "off" else None

    def collection_only() -> Dict[str, str]:
        """The lab's instruments whose card only the instrument collection has (neither Kelvin itself nor the lab's own
        cards), with that card: switched off, the collection would leave them out of the lab from its next start."""
        without = lab_registry(home, None)
        return {n: ic.card for n, ic in runtime.lab.config.instruments.items() if ic.card not in without}

    runtime.collection = collection_on()
    default_data = home / "lab"                           # runs, record and reports unless the user chose a folder
    loop_ref: Dict[str, Any] = {}
    session: Dict[str, Any] = {"user": None}              # who is signed in (with accounts); everyone is equal
    nobody = home / "lab"                                 # the record of what happens while nobody is signed in
    signed_in_now = None if accounts is None else (lambda: session["user"] is not None)

    def user_default_data() -> Path:
        if accounts is None and runtime.lab_folder is not None:   # this lab's own folder (labfolders.py)
            return lab_data_folder(home, runtime.lab, runtime.lab_info, record=False)
        return accounts.data_dir(session["user"]) if accounts is not None and session["user"] else default_data

    async def card_model() -> str:
        """The model that writes cards: the default one (Settings' choice, else Claude Opus)."""
        keys = [m["key"] for g in (await agent.models())["groups"] for m in g["models"]]
        key = default_model(keys, agent.model_key(settings.get("default_model") or ""))
        if key:
            return key
        raise ValueError("no model to write the card with: add an API key in Settings → Models")

    def defaults_of(models: Dict[str, Any]) -> Dict[str, Any]:
        """The model new chats start with (Settings' choice while it is offered, else Claude Opus:
        settings.default_model) and what Automatic stands for now, which Settings shows."""
        keys = [m["key"] for g in models["groups"] for m in g["models"]]
        return {"default_model": default_model(keys, agent.model_key(settings.get("default_model") or "")),
                "auto_model": default_model(keys)}

    async def ask_plainly(key: str, system: str, prompt: str, wait: float) -> Tuple[str, str]:
        """A model's answer outside any turn, with its key, for a tool's worker (a card's draft, a VI's translation and
        its second opinion). Its service's refusal, or no answer in time, is a ValueError in one plain line, never a
        key (agent.failure), which the tool's result quotes in the chat."""
        provider, model_id = agent.provider_for(key)
        try:
            return await asyncio.wait_for(review.ask(provider, model_id, system, prompt), wait), key
        except Exception as e:
            raise ValueError(agent.failure(key, e)) from None

    def ask_model(system: str, prompt: str) -> Any:
        """Ask the card model from a worker thread (the providers live on the server's event loop)."""
        loop = loop_ref.get("loop")
        if loop is None:
            raise RuntimeError("Kelvin is still starting")

        async def go() -> Any:
            return await ask_plainly(await card_model(), system, prompt, 300)
        return asyncio.run_coroutine_threadsafe(go(), loop).result(timeout=330)

    def search_web(query: str) -> List[str]:
        """Web addresses for a query, through the card model's service if it can search, else another (websearch.py);
        none when searching outside the lab is switched off."""
        loop = loop_ref.get("loop")
        if loop is None or not runtime.literature.enabled:
            return []

        async def go() -> List[str]:
            from . import websearch
            try:
                key = await card_model()
            except ValueError:
                key = ""
            found, _, problems = await websearch.search(agent.providers, key, query, 6)
            if problems and not found:
                setup_log.info("  web search: %s", "; ".join(problems))
            return [r["url"] for r in found]
        return asyncio.run_coroutine_threadsafe(go(), loop).result(timeout=330)

    def write_card(found: Dict[str, Any]) -> Dict[str, Any]:
        r = autocard.make_card(found, runtime.cards_dir, ask_model, builtin_ids=kelvin_ids(runtime.collection),
                               log=lambda m: setup_log.info("  %s", m), search=search_web, catalog=runtime.collection,
                               drivers_dir=home / "drivers")   # the open driver libraries' file lists (drivercode.py)
        if r.get("path"):   # usable at once in Lab setup, like a card a person saves
            runtime.refresh_cards([r["card_id"]])
            runtime.config_changed("Kelvin (setup)", "wrote a draft card for %s" % (found.get("model") or
                                                                                    r["card_id"]), "card")
        return r

    def sync_collection() -> Dict[str, Any]:
        """Bring the instrument collection's copy here up to date (the network). Cards for models the lab's registry
        has none for can be used at once; a newer card for one it has is used when the lab is next opened."""
        status = collection.sync()
        if runtime.collection is not None:
            runtime.refresh_cards([c.id for c in collection.cards() if c.id not in runtime.lab.registry])
        return status

    setup = AutoSetup(runtime, settings, home, can_switch=lambda: busy_problem() is None, make_card=write_card)
    runtime.card_writer = write_card                      # draft_card: a card for an instrument someone named

    def vi_model(purpose: str, attribution: Dict[str, Any]) -> Callable[[str, str], Tuple[str, str]]:
        """The model a VI's translation ("translate") or its second opinion ("review") is asked of: the asking chat's
        own (the reviewer the person chose, for a second opinion), else the default model; ValueError when the
        chat's project's rules don't allow it (or confidential work would go through the Kelvin hub), so the VI
        never leaves for a model they exclude."""
        loop = loop_ref.get("loop")
        if loop is None:
            raise ValueError("Kelvin is still starting")
        chat = None
        if (attribution or {}).get("chat"):
            try:
                chat = agent.store.load(str(attribution["chat"]))
            except Exception:
                chat = None

        async def pick() -> str:
            reviewer = agent.settings.get("reviewer") if agent.settings else ""
            if purpose == "review" and reviewer:
                return agent.model_key(reviewer)
            if chat is not None and chat.get("model"):
                return str(chat["model"])
            try:
                return await card_model()
            except ValueError:   # card_model says it in a card's words
                raise ValueError("no model to translate the VI with: add an API key in Settings → Models") from None
        key = asyncio.run_coroutine_threadsafe(pick(), loop).result(timeout=60)
        if chat is not None:
            why = agent.not_here(chat, key)
        else:   # a project's work without a chat: its rules, and confidential work never through the hub
            why = agent.not_for_project({"rules": (attribution or {}).get("rules"),
                                         "confidential": (attribution or {}).get("confidential")}, key)
        if why:
            raise ValueError(why)

        def ask(system: str, prompt: str) -> Tuple[str, str]:
            return asyncio.run_coroutine_threadsafe(ask_plainly(key, system, prompt, 600), loop).result(timeout=630)
        return ask
    runtime.vi_model = vi_model                           # translate_vi: a VI into an experiment, by the chat's model

    def lab_changed(what: str) -> None:
        """Kelvin changed the lab itself: keep it in Settings; an instrument it added gets its folder, settings and
        manual."""
        settings.set_switched_off(runtime.lab.config.name, runtime.lab.switched_off)
        if what == "added" and auto_setup:
            setup.start("lab changed")

    runtime.lab_changed = lab_changed
    runtime.switched_off_for = settings.switched_off
    tasks: List[asyncio.Task] = []

    def configure_literature() -> None:
        runtime.idle_off_s = settings.idle_off_minutes * 60 or None     # light left on idle goes to safe after this
        runtime.idle_off_all = settings.get("idle_off_all") == "on"     # and other outputs too, when chosen
        runtime.literature.enabled = settings.get("literature") != "off"
        runtime.literature.openalex_key = settings.get("openalex_api_key") or ""
        runtime.scan_network = settings.get("scan_network") != "off"   # scans also look on the local network
        runtime.collection = collection_on()                            # scans, cards and experiments use it
        runtime.auto_report = settings.get("auto_report") or "both"     # a report after every run and queue
        runtime.report_kinds = set(settings.report_kinds)                # scan, device and project reports

    def phones_away() -> int:
        """Phones that see this person's requests and alarms (the Kelvin app, while it is open): those with their own
        token (Settings → Phone) while phone access is on (Kelvin listens for them) and, while this Kelvin is on the
        hub, those that reached it through the hub in the last 30 days."""
        direct = settings.devices if remote.port is not None else []
        try:
            online = relay_link.state == "online"
        except NameError:   # asked before the hub link exists
            online = False
        if not online:
            return len(direct)
        own = {d.get("phone") for d in direct if d.get("phone")}
        since = time.time() - 30 * 86400
        return len(direct) + sum(1 for p in settings.hub_phones
                                 if p["id"] not in own and float(p.get("last") or 0) > since)

    def configure_notifications() -> None:
        try:   # the webhook, email and the heartbeat: each off until a person sets it up
            runtime.notifier.configure(settings.get("webhook"), settings.notify_kinds, email=settings.email(),
                                       heartbeat=settings.get("heartbeat"), heartbeat_s=settings.heartbeat_s)
        except ValueError:
            runtime.notifier.configure(None, settings.notify_kinds)
        runtime.notifier.phones = phones_away   # the Kelvin app sees requests and alarms
        if hasattr(runtime.approver, "escalate_s"):   # a request nobody answered here waits this long for the phone
            runtime.approver.escalate_s = settings.approval_wait_s
        from ..notify import email_from   # where the lab owner hears of safety changes, whoever is signed in
        target = runtime.roles.notify_target()
        try:
            mail = target.get("email") if isinstance(target.get("email"), dict) else None
            runtime.notifier.configure_owner(target.get("webhook"), email_from(**mail) if mail else None)
        except (TypeError, ValueError):
            runtime.notifier.configure_owner(None, None)

    @asynccontextmanager
    async def lifespan(app: Starlette):
        loop_ref["loop"] = asyncio.get_running_loop()
        await agent.start()
        tasks.append(asyncio.ensure_future(agent.waker.run()))   # chats continued later (wakeups.py)
        configure_notifications()
        configure_literature()
        await asyncio.to_thread(runtime.config_noticed)   # the lab config and cards as they are, in their history
        await start_phone()
        wiring.start(runtime)   # the watches; what a restart left; outputs left on idle; runs a crash ended
        if updater is not None:   # look for a newer Kelvin soon after start, then twice a day
            tasks.append(asyncio.ensure_future(update_loop()))
        if auto_setup or runtime.lab.connecting:   # connect the person's lab Kelvin opened before connecting it; find
            setup.start("start" if auto_setup else "connect")   # and set up instruments (or say why not)
        hub.wake = asyncio.Event()
        if HUB_SHARING:
            tasks.append(asyncio.ensure_future(hub_loop()))
        if accounts is not None:   # phones through the Kelvin hub, while someone is signed in with a Kelvin account
            relay_link.wake = asyncio.Event()
            tasks.append(asyncio.ensure_future(relay_link.run()))
        if sync_collection:   # the instrument collection, while it is switched on
            loop_ref["collection"] = asyncio.Event()
            tasks.append(asyncio.ensure_future(collection_loop()))
        try:
            yield
        finally:
            hub.stopping = True   # a sync in progress stops before its next request
            for t in tasks:
                t.cancel()
            await asyncio.to_thread(shells.close_all, "Kelvin quit")   # the Terminal's shells never outlive Kelvin
            runtime.stop_watching()
            await remote.stop()
            await agent.close()
            # every instrument let go of, each on a thread of its own: one that hangs can't keep Kelvin from quitting
            stuck = await asyncio.to_thread(runtime.close_instruments, CLOSE_INSTRUMENTS_S)
            if stuck:
                log.warning("still closing as Kelvin quits: %s", ", ".join(stuck))

    def error(status: int, message: str) -> JSONResponse:
        return JSONResponse({"error": message}, status_code=status)

    def needs_owner(body: Any, what: Optional[str] = "Changing limits or the lab config",
                    owner: bool = True) -> Optional[JSONResponse]:
        """403 (the portal then asks for it) unless no lab owner's PIN is set or the body has it ({pin}). With the
        lab's roles, a trainee is refused whatever the PIN (what: the change, in words; None: anyone, with the
        PIN). owner=False: the roles only."""
        try:
            if what:
                runtime.not_for_trainees(what)
        except PermissionError as e:
            return JSONResponse({"error": str(e), "role": "trainee"}, status_code=403)
        if not owner:
            return None
        with runtime.pin_for((what or "a change that needs the PIN").lower(), "human (portal)"):   # a wrong one's record
            why = runtime.owner.check(body.get("pin") if isinstance(body, dict) else None) if runtime.owner else None
        return pin_refused(runtime.owner_refusal(why)) if why else None

    def pin_refused(why: str) -> JSONResponse:
        """403 for want of the lab owner's PIN: the portal asks for it, naming the owner, and offers to ask them
        (POST /api/owner/ask). "this needs the lab owner's PIN" named nobody (Jordan, F095)."""
        return JSONResponse({"error": why, "pin": True, "owner": runtime.owner_said()}, status_code=403)

    async def ask_owner(request: Request) -> Response:
        """POST {what}: a person asks the lab owner for what needs them (the PIN prompt's Ask button): to the owner
        wherever they hear of safety changes, and the record. Changes nothing."""
        try:
            body = await request.json()
        except ValueError:
            body = {}
        what = str((body or {}).get("what") or "") if isinstance(body, dict) else ""
        said = await asyncio.to_thread(runtime.ask_owner, what, person(request))
        return JSONResponse({"ok": True, "message": said})

    async def owner_pin(request: Request) -> Response:
        """GET: whether the lab owner's PIN is set. POST {pin, old}: set it, change it, or remove it (pin empty);
        once one is set, only with it (old). Not removed while the lab has roles, which change with it. On this
        computer only (phones never reach this)."""
        if request.method == "POST":
            body = await request.json()
            if not str(body.get("pin") or "").strip() and runtime.roles.on:
                return error(409, "The lab has roles, and they change with the PIN: give no one a role first "
                                  "(Lab roles, below), then remove the PIN.")
            try:   # removed, auto mode goes back to asking (it needs the PIN)
                runtime.set_owner_pin(body.get("pin"), body.get("old"), person(request))
            except ValueError as e:
                return JSONResponse({"error": str(e), "pin": True}, status_code=403 if runtime.owner.is_set else 400)
            runtime.gate.log.write("owner_pin", by=person(request), account=runtime.user,
                                   change="set" if runtime.owner.is_set else "removed")
            await asyncio.to_thread(runtime.audit_event, "the lab owner's PIN %s" % (
                "set" if runtime.owner.is_set else "removed: anyone may change limits, auto mode and Hands on"),
                person(request), "", not runtime.owner.is_set)
        return JSONResponse({"set": runtime.owner.is_set})

    async def index(request: Request) -> Response:
        # version-stamp the assets so a browser never runs a stale copy after an update
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        for name in STATIC_FILES:
            if name.endswith((".js", ".css")) and (STATIC / name).exists():
                stamp = str(int((STATIC / name).stat().st_mtime))
                page = page.replace('"/static/%s"' % name, '"/static/%s?v=%s"' % (name, stamp))
        return Response(page, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-store"})

    async def static(request: Request) -> Response:
        name = request.path_params["name"]
        if name not in STATIC_FILES or not (STATIC / name).exists():
            return error(404, "not found")
        return FileResponse(STATIC / name, headers={"Cache-Control": "no-cache"})

    async def bootstrap(request: Request) -> Response:
        models = await agent.models()
        return JSONResponse(dict(defaults_of(models), **{
            "lab": runtime.lab.config.name,
            "simulated": all(i.simulated for i in runtime.lab.instruments.values()),
            "chats": store.list(), "projects": store.projects(), "models": models,
            "settings": settings.public(), "active": agent.active, "answering": agent.answering(),
            "can_quit": on_quit is not None,
            "account": session_data(),
            "claude_code": claude_code_enabled(),
            "hub_sharing": HUB_SHARING,
            "update": update_summary(updater, settings.updates),
            "version": __version__,
        }))

    # ------------------------------------------------------------------ people (accounts.py)

    def running_for() -> Optional[str]:
        """What keeps Kelvin from changing person now, if anything."""
        problem = busy_problem()
        if problem:
            return problem
        if runtime.queue.state in ("running", "pausing"):
            return "The queue is running; wait for it to finish or stop it first."
        return None

    def session_data() -> Dict[str, Any]:
        if accounts is None:
            return {"accounts_on": False, "user": None}
        user = session["user"]
        listed = accounts.list()
        busy = running_for()
        on = central_on()
        return {"accounts_on": True, "accounts": listed,
                "user": {"name": user.get("display") or user["name"], "password": bool(user.get("hash")),
                         "email": user.get("email"), "central": bool(user.get("email"))} if user else None,
                # the person's role in the lab and what it lets them do (Settings → Account; Jordan F015, Q005)
                "role": runtime.role_view() if user else None,
                "suggest": "" if listed else suggested_name(),
                "busy": busy, "busy_user": runtime.user if busy else None,
                "legacy": not listed and has_legacy(home) and not accounts.legacy_taken(),
                "central": on, "hub": hub_address(), "account_url": hub_address() + "/account" if on else None,
                "unlinked": accounts.unlinked() if on else [],
                "relay": dict(relay_link.view(), on=settings.get("phone_relay") != "off") if on else None,
                "setup": setup_brief()}

    def setup_brief() -> Optional[Dict[str, Any]]:
        """What the instrument setup is doing, for the sign-in screen: the step, not the instruments (anyone at the
        screen sees it). None when it isn't at work."""
        s = runtime.setup_status
        if s.get("state") not in SETUP_STEPS:
            return None
        text = {"connecting": "Connecting the lab's instruments", "scanning": "Looking for connected instruments",
                "drafting": "Writing the card for an instrument Kelvin doesn't know yet",
                "reading": "Reading the instruments' settings"}[s["state"]]
        if s.get("steps"):
            text += " (%s of %s)" % (s.get("step"), s["steps"])
        return {"state": s["state"], "message": text}

    # ------------------------------------------------------------------ phones through the Kelvin hub (relay.py)

    relay_app: Dict[str, Any] = {}

    def relay_target() -> Optional[Tuple[str, str, str]]:
        """(the hub, the person's token there, their name) while someone is signed in with a Kelvin account and
        hasn't switched phones through the hub off (Settings -> Account)."""
        user = session["user"]
        if user is None or not central_on() or settings.get("phone_relay") == "off":
            return None
        token = settings.get("account_token")
        return (hub_address(), token, user["name"]) if token else None

    # ------------------------------------------------------------------ sharing on the Kelvin hub (hubsync.py)

    def hub_account() -> Optional[Tuple[str, str, str]]:
        """(the hub, the signed-in person's token there, the place on the hub what Kelvin shares goes to: their
        account and this computer) while someone is signed in with a Kelvin account. Sharing has no sign-in of its
        own: a connection of its own ended this one on the hub (it retired the computer's id)."""
        user = session["user"]
        if user is None or not user.get("email") or not central_on():
            return None
        token = settings.get("account_token")
        if not token:
            return None
        return hub_address(), token, "%s|%s" % (str(user["email"]).lower(), settings.installation_id())

    def hub_wake() -> None:
        """The person's sign-in or their choice changed (often in a worker thread): a sync going with what was before
        stops, and the next one starts at once."""
        hub.refresh()
        loop = loop_ref.get("loop")
        if loop is not None and hub.wake is not None:
            loop.call_soon_threadsafe(hub.wake.set)

    def relay_hello() -> Dict[str, Any]:
        return {"name": socket.gethostname()[:80], "version": __version__, "direct": remote.port is not None}

    def unshared_project(pid: Any) -> bool:
        from ..hub.db import project_shared
        if not pid or pid == "general":
            return False
        try:
            return not project_shared(store.project(str(pid)))
        except KeyError:
            return True   # a project that is gone: Kelvin can't tell whether it was shared

    def unshared_chat(chat_id: str) -> bool:
        from ..hub.client import shareable_chat
        try:
            chat = store.load(chat_id)
        except (KeyError, OSError, ValueError):
            return False   # the portal says it isn't there
        return not shareable_chat(chat) or unshared_project(store.project_of(chat_id))

    def unshared_meta(meta: Any) -> bool:
        if not isinstance(meta, dict):
            return False
        return bool(meta.get("incognito") or meta.get("unshared") or meta.get("confidential") or meta.get("rules")
                    or meta.get("unpublished")) or unshared_project(meta.get("project"))

    def unshared_run(run_id: str) -> bool:
        live = runtime.live_view(10 ** 9) or {}
        if live.get("run_id") == run_id and live.get("status") == "running":
            return unshared_meta(runtime.running_meta)
        try:
            meta = rundata.meta(runtime.runs / run_id)
        except Exception:   # whose it is can't be read: kept apart
            return True
        return unshared_meta(meta)

    NOT_THROUGH_HUB = ("That is unshared work (unpublished, confidential or limited to some models, or incognito), "
                       "so it doesn't go through the Kelvin hub. Open it on the lab network or through Tailscale.")

    def analysis_runs(path: str, body: bytes, query: str) -> List[str]:
        """The runs an Analysis pane request names, read as its route reads them (workbench.run_ids): its spec's,
        "last" when it names none, or every ?run= given; the subagent's (/auto), its one run."""
        from urllib.parse import parse_qs
        if path.rstrip("/").endswith("/columns"):
            asked = parse_qs(query or "").get("run") or ["last"]
        elif path.rstrip("/").endswith("/auto"):
            try:
                ask = json.loads(body or b"{}")
            except ValueError:
                ask = {}
            asked = [str(ask.get("run") or "").strip() or "last"] if isinstance(ask, dict) else ["last"]
        else:
            try:
                ask = json.loads(body or b"{}")
            except ValueError:
                ask = {}
            try:
                asked = workbench.run_ids(ask.get("spec") if isinstance(ask, dict) else None)
            except workbench.AnalysisError:   # the route refuses it too
                asked = []
        return [str(r).strip() or "last" for r in asked]

    NAME_THE_RUN = ("Through the Kelvin hub, Analysis reads only the runs a request names (the pane names them), so "
                    "unshared work never passes the hub: name the run.")

    def relay_private(method: str, path: str, body: bytes, query: str = "") -> Optional[str]:
        """Why a phone's request through the Kelvin hub would reach unshared work (None: it doesn't). The hub sees
        what passes through it, and unshared work never goes to the hub."""
        parts = path.strip("/").split("/")   # ["api", "chats", <id>, ...]
        kind = parts[1] if len(parts) > 1 else ""
        if kind == "analysis":
            named = analysis_runs(path, body, query)
            if "last" in named:   # resolved later, on the pane's own threads: a run that starts meanwhile could be read
                return NAME_THE_RUN
            if any(unshared_run(r) for r in named):
                return NOT_THROUGH_HUB
        if kind == "reports":
            return "Reports open through the Kelvin hub from a run; the report library is on the Kelvin computer."
        if kind == "chats" and len(parts) == 2 and method == "POST":
            try:
                ask = json.loads(body or b"{}")
            except ValueError:
                ask = {}
            if isinstance(ask, dict) and (ask.get("incognito") or unshared_project(ask.get("project"))):
                return NOT_THROUGH_HUB
        if kind == "chats" and len(parts) > 2 and unshared_chat(parts[2]):
            return NOT_THROUGH_HUB
        if kind == "runs" and len(parts) > 2 and parts[2] != "stop" and unshared_run(parts[2]):
            return NOT_THROUGH_HUB
        if kind == "projects" and len(parts) > 2 and parts[2] != "general" and unshared_project(parts[2]):
            return NOT_THROUGH_HUB
        if kind == "approvals" and len(parts) > 2 and method == "POST":
            try:
                ask = json.loads(body or b"{}")
            except ValueError:
                ask = {}
            card = next((p for p in getattr(runtime.approver, "pending_list", lambda: [])() if p.get("id") == parts[2]),
                        {})
            if isinstance(ask, dict) and ask.get("approve") and card.get("unshared"):   # a card it never saw
                return ("That request is unshared work's, so its card doesn't go through the Kelvin hub: approve it "
                        "where you can see it, on the lab network or through Tailscale. Decline works from here.")
        return None

    UNSHARED_CARD = "Open Kelvin on the lab network or through Tailscale to see it."

    def hub_state(data: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
        """The lab's state (/api/state) for a phone through the Kelvin hub: what keeps the lab safe stays (that a run
        is on and how far, Stop, that a request waits and its Decline, alarms, the instruments' values), without
        the names and data of unshared work: its cards and notices, queue items, watches' notes, the mounted sample,
        the record's lines, the chats it continued."""
        hidden = 0
        out = dict(data)

        def card(entry: Dict[str, Any]) -> Dict[str, Any]:   # only what names nothing: not its translation (shown)
            kept = {k: entry[k] for k in ("id", "seconds_left", "where", "escalated", "unshared", "answer", "by", "at")
                    if k in entry}
            return dict(kept, title="A request of unshared work", items=[UNSHARED_CARD], lessons=[], figures=[],
                        reasons=[])
        if isinstance(data.get("pending"), list):
            out["pending"] = [card(p) if isinstance(p, dict) and p.get("unshared") else p for p in data["pending"]]
        if isinstance(data.get("history"), list):
            out["history"] = [card(p) if isinstance(p, dict) and p.get("unshared") else p for p in data["history"]]
        if isinstance(data.get("notices"), list):
            kept = []
            for n in data["notices"]:
                if isinstance(n, dict) and n.get("unshared"):
                    hidden += 1   # an alarm keeps its reading (its title); its note goes
                    n = dict(n, text="") if n.get("kind") == "alarm" and not str(n.get("title", "")).startswith(
                        "Waiting for") else dict(n, title="A notice of unshared work", text=UNSHARED_CARD)
                kept.append(n)
            out["notices"] = kept
        queue = data.get("queue")
        if isinstance(queue, dict) and isinstance(queue.get("items"), list):
            items, names = [], []
            for i in queue["items"]:
                if isinstance(i, dict) and runtime.unshared_work(i):
                    names.append(str(i.get("name") or ""))
                    i = dict(i, name="an item of unshared work", text="", note="", message="", run_id=None,
                             folder=None, summary="", params={}, settable={}, notes={}, set={}, stabilize=None,
                             problem="",
                             **({"progress": dict(i["progress"], run_id="unshared")}
                                if isinstance(i.get("progress"), dict) and i["progress"].get("run_id") else {}))
                    hidden += 1
                items.append(i)
            reason = str(queue.get("reason") or "")
            last = queue.get("last")
            out["queue"] = dict(queue, items=items, reason="at an item of unshared work" if any(
                n and n in reason for n in names) else reason, last=dict(last, lines=[
                    "The queue's account names unshared work. " + UNSHARED_CARD]) if isinstance(last, dict)
                and last.get("unshared") else last, name="" if names else queue.get("name"))   # a person's words
        if isinstance(data.get("watches"), list):
            out["watches"] = hub_watches(data["watches"])
        mounted = data.get("mounted")
        if isinstance(mounted, dict) and unshared_project(mounted.get("project")):
            out["mounted"] = dict(mounted, project_name="unshared work", device_name="a sample of unshared work")
        work = unshared_meta(runtime.live_meta) and (runtime.live or {}).get("status") == "running"
        running = next((i for i in runtime.queue.items if i.status == "running"), None)
        if work or (running is not None and runtime.unshared_work(running.whose())):
            out["busy"] = "running a scan of unshared work" if data.get("busy") else data.get("busy")
        elif data.get("busy"):   # what Kelvin does for unshared work (a recipe, a chat's call): unnamed
            with runtime.viewing(Viewer()):
                out["busy"] = runtime.busy_shown(data["busy"])
        if work or any(isinstance(p, dict) and p.get("unshared") for p in data.get("pending") or []):
            out["instruments"] = [dict(i, in_use="it is in use (unshared work)") if isinstance(i, dict)
                                  and i.get("in_use") else i for i in data.get("instruments") or []]
        if isinstance(data.get("events"), list):   # the record's lines again, without unshared work's
            with runtime.viewing(Viewer()):   # the latest the Lab panel read (never held by a stalled data folder)
                lines = runtime.panel_events(runtime.seen_events(runtime.latest_events()))
            hidden += max(0, len(data["events"]) - len(lines))
            out["events"] = lines
        if isinstance(data.get("incident"), dict):   # what a restart cut short: unshared work unnamed
            with runtime.viewing(Viewer()):
                out["incident"] = runtime.incident_view()
            hidden += sum(1 for k in ("runs", "queue") for a, b in zip(data["incident"].get(k) or [],
                                                                      (out["incident"] or {}).get(k) or []) if a != b)
        if isinstance(data.get("wakes"), list):
            out["wakes"] = [dict(w, text="", note="") if isinstance(w, dict) and unshared_chat(str(w.get("chat_id")))
                            else w for w in data["wakes"]]
        woke = data.get("woke")
        if isinstance(woke, dict) and unshared_chat(str(woke.get("chat_id"))):
            out["woke"] = dict(woke, title="a chat of unshared work", why="")
        return out, hidden

    def hub_watches(watches: List[Any]) -> List[Any]:
        """Watches for a phone through the Kelvin hub: those unshared work added keep their rule, not their note, and
        none names a sample of unshared work it was made for."""
        mounted = runtime.mounted or {}
        sample = str(mounted.get("device_name") or "") if unshared_project(mounted.get("project")) else ""
        out = []
        for w in watches:
            if isinstance(w, dict):
                theirs = w.get("id") in runtime.unshared_watches
                if theirs:
                    w = dict(w, note="")
                if w.get("device") and (theirs or w.get("device") == sample):
                    w = dict(w, device="a sample of unshared work")
            out.append(w)
        return out

    def relay_trim(method: str, path: str, data: Any) -> Tuple[Any, int]:
        """An answer through the Kelvin hub without unshared work, and how much was left out."""
        from ..hub.client import shareable_chat
        from ..hub.db import project_shared
        hidden = 0

        def chats(items: Any) -> Any:
            nonlocal hidden
            if not isinstance(items, list):
                return items
            kept = [c for c in items if isinstance(c, dict) and shareable_chat(c)
                    and not unshared_project(c.get("project"))]
            hidden += len(items) - len(kept)
            return kept

        def projects(items: Any) -> Any:
            nonlocal hidden
            if not isinstance(items, list):
                return items
            kept = [p for p in items if isinstance(p, dict) and project_shared(p)]
            hidden += len(items) - len(kept)
            return kept

        if path == "/api/chats":
            data = chats(data)
        elif path == "/api/projects":
            data = projects(data)
        elif path == "/api/bootstrap" and isinstance(data, dict):
            data = dict(data, chats=chats(data.get("chats")), projects=projects(data.get("projects")))
        elif path == "/api/runs" and isinstance(data, dict) and isinstance(data.get("runs"), list):
            kept = [r for r in data["runs"] if not unshared_run(str(r.get("run_id") or ""))]
            hidden += len(data["runs"]) - len(kept)
            data = dict(data, runs=kept)
        elif path in ("/api/state", "/api/live") and isinstance(data, dict):
            live = data.get("live")   # both answer {"live": the running (or last) plan's view, ...}
            if isinstance(live, dict) and (
                    (live.get("status") == "running" and unshared_meta(runtime.running_meta))
                    or (live.get("run_id") == (runtime.live or {}).get("run_id")
                        and unshared_meta(runtime.live_meta))):   # while it runs, and after it ended
                live = dict(live, plan="a scan of unshared work", rows=[], trace=None, run_id="unshared")
                hidden += 1
                data = dict(data, live=live)
            if path == "/api/state":
                data, n = hub_state(data)
                hidden += n
        elif path == "/api/watches" and isinstance(data, dict) and isinstance(data.get("watches"), list):
            data = dict(data, watches=hub_watches(data["watches"]))
        elif path == "/api/watches" and method == "POST" and isinstance(data, dict) and data.get("id"):
            data = hub_watches([data])[0]   # the watch the phone added
        return data, hidden

    relay_link = RelayLink(lambda *a: relay_app["app"](*a), relay_target, relay_hello, relay_private, relay_trim)
    relay_link.seen = lambda phone: settings.saw_hub_phone(str(phone["id"])[:80],   # who can answer from away
                                                           str(phone.get("name") or "Phone")[:80])

    def relay_wake() -> None:
        """Someone signed in or out (often in a worker thread): the relay looks again at once."""
        loop = loop_ref.get("loop")
        if loop is not None:
            loop.call_soon_threadsafe(relay_link.wake.set)

    # ------------------------------------------------------------------ central Kelvin accounts (central.py)

    def hub_address() -> str:
        return settings.account_hub or central.DEFAULT_HUB

    def central_on() -> bool:
        """People sign in with their central Kelvin account, once this computer knows the hub (else local
        accounts, as before)."""
        return accounts is not None and bool(hub_address())

    def draw_pages(pdf: bytes) -> List[Tuple[str, bytes]]:
        """A PDF's pages as pictures, drawn by the Kelvin hub (which keeps nothing), for a model that sees pictures
        but can't read PDFs (agent.py). RuntimeError: no one is signed in to the hub, or it can't draw them now."""
        token = settings.get("account_token") if central_on() else None
        if not token:
            raise RuntimeError("Kelvin isn't signed in to the Kelvin hub")
        try:
            return central.Central(hub_address()).draw_pages(token, pdf)
        except (central.Unreachable, central.CentralError) as e:
            raise RuntimeError(str(e))

    agent.draw = draw_pages
    agent.team = team

    def central_sign_in(email: str, password: str, link: Optional[str] = None, link_password: str = "",
                        old_password: str = "", answer: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Sign a person in with their central Kelvin account: the hub checks the password (or, when Kelvin can't
        reach it, the verifier this computer kept from their last sign-in here). The first time on this computer they
        may take over an account from before central accounts (link), keeping its chats, data and keys; otherwise
        they get a new one here. Keys sealed with a password changed elsewhere are re-sealed when the old password is
        given (old_password), else they stay unreadable. Raises PermissionError (wrong password, too many tries),
        ConnectionError (offline, never signed in here), ValueError or RuntimeError (Kelvin busy)."""
        email = " ".join(str(email or "").split()).lower()
        if not email or not password:
            raise ValueError("Give your email and password.")
        account = accounts.find_email(email)
        online = True
        if answer is None:
            try:
                answer = central.Central(hub_address()).sign_in(email, password, settings.installation_id())
            except central.Unreachable as e:
                online = False
                if account is None:
                    raise ConnectionError("%s The first sign-in on a computer needs the hub; after that, Kelvin "
                                          "signs you in here offline too." % e)
                if not accounts.matches(account["name"], password):
                    raise PermissionError("Wrong password. (Kelvin can't reach the hub now, so it checked the "
                                          "password this computer knows.)")
            except central.CentralError as e:   # the hub's no stands: never the password this computer keeps instead
                if e.status in (401, 403, 429):
                    raise PermissionError(str(e))
                raise ValueError(str(e))
        display = ((answer or {}).get("user") or {}).get("name") or ""
        if account is None:   # their first sign-in on this computer
            choices = accounts.unlinked()
            if choices and link is None:
                return {"link": choices}
            if link:
                try:
                    previous = accounts.find(link)
                except KeyError:
                    raise ValueError("There is no account %s on this computer." % link)
                if previous.get("email"):   # already someone's Kelvin account
                    raise ValueError("%s is already linked to a Kelvin account." % link)
                if previous.get("hash") and not accounts.matches(link, link_password):
                    raise PermissionError("That isn't the password of %s on this computer." % link)
                account = accounts.link(link, email, display)
                before = link_password if previous.get("hash") else ""
            else:
                first = not accounts.list()
                account = accounts.create_central(display or email, email, password, first and has_legacy(home))
                if first:
                    settings.adopt(accounts.settings_path(account))
                before = ""
        elif accounts.matches(account["name"], password):
            before = password
        elif old_password and accounts.matches(account["name"], old_password):
            before = old_password
        else:
            before = None   # changed elsewhere, and the old one not given: what was sealed with it stays sealed
        if before is not None and before != password:
            from .settings import reseal
            reseal(accounts.dir(account), cipher_for(before, account) if before else None,
                   cipher_for(password, accounts.find(account["name"])))
        account = accounts.set_verifier(account["name"], password)
        if display and account.get("display") != display:
            account = accounts.link(account["name"], email, display)
        sign_in(account, password)
        if online and answer and answer.get("access_token"):
            settings.put_secret("account_token", answer["access_token"])   # encrypted with their password
            relay_wake()   # sign_in's wake can reach the relay before the token is kept: look again with it
            hub.wait_for_terms(terms_of(hub_address(), answer) if answer.get("needs_consent") else None)
            hub_wake()     # sharing goes on with this token: signing in replaced the one before on the hub
            if providers is None:   # and the hub's models (hubmodels.py) come with this token, not the one before:
                agent.providers = make_providers(settings, signin)   # signing in replaced that one on the hub
        from .settings import unreadable
        return {"signed_in": True, "offline": not online,
                "keys_sealed": before is None and unreadable(accounts.dir(account), settings.cipher) > 0,
                "needs_consent": bool((answer or {}).get("needs_consent")),
                # the terms to agree to on the sign-in screen, here in Kelvin (POST /api/hub/terms)
                "terms": terms_of(hub_address(), answer) if (answer or {}).get("needs_consent") else None,
                # at the address Kelvin reaches the hub by, as terms_of's: never an address the hub's answer gives,
                # which the page puts behind a link as it is (a javascript: one would run there)
                "account_url": hub_address() + "/account"}

    async def central_call(fn: Any, *args: Any) -> Response:
        """Run a central sign-in step and say how it went, as the sign-in screen expects."""
        try:
            result = await asyncio.to_thread(fn, *args)
        except PermissionError as e:
            await asyncio.sleep(1)   # no fast guessing
            return error(401, str(e))
        except ConnectionError as e:
            return error(503, str(e))
        except ValueError as e:
            return error(400, str(e))
        except (RuntimeError, OSError) as e:
            return error(409, str(e))
        if result.get("link"):
            return JSONResponse(dict(session_data(), link=result["link"]))
        return JSONResponse(dict(session_data(), **result))

    async def session_reset(request: Request) -> Response:
        """POST {email}: the hub mails a link to choose a new password (it says the same whether or not the account
        exists)."""
        if not central_on():
            return error(404, "This computer has no Kelvin hub for accounts.")
        email = str((await request.json()).get("email") or "")
        try:
            await asyncio.to_thread(central.Central(hub_address()).reset, email)
        except central.Unreachable as e:
            return error(503, str(e))
        except central.CentralError as e:
            return error(e.status if e.status in (400, 429) else 400, str(e))
        return JSONResponse({"ok": True})

    async def session_hub(request: Request) -> Response:
        """POST {url, pin}: the Kelvin hub this computer's people sign in to ("" for Kelvin's own). Every sign-in here
        sends it their email and password, so it changes only with the lab owner's PIN; with no PIN set, only while
        nobody else has an account on this computer (so nobody can quietly point the others' sign-in at a hub of
        their own)."""
        if accounts is None:
            return error(404, "Kelvin runs without accounts here.")
        body = await request.json()
        refused = needs_owner(body, None)   # the lab owner's PIN, when one is set
        if refused:
            return refused
        me = str((session["user"] or {}).get("name") or "").lower()
        if not runtime.owner.is_set and any(a["name"].lower() != me for a in accounts.list()):
            return error(403, "Others have accounts on this computer, so the Kelvin hub they sign in to changes only "
                              "with the lab owner's PIN: set one in Settings → Instruments → Lab owner's PIN, then "
                              "change the hub.")
        url = str(body.get("url") or "").strip().rstrip("/")
        if url:
            from ..hub.client import HubClientError, check_url
            try:
                url = check_url(url)
            except HubClientError as e:
                return error(400, str(e))
        settings.set_account_hub(url)
        return JSONResponse(session_data())

    def sign_in(account: Dict[str, Any], password: str) -> None:
        """Serve this person: their settings and keys, chats, ChatGPT sign-in, data folder and record. The
        instruments, cards and the lab's instrument log stay as they are: they are everyone's."""
        same = runtime.user == account["name"]   # back to their own work, maybe still running: nothing to switch
        problem = None if same else running_for()
        if problem:
            raise RuntimeError(("Kelvin is still doing %s's work. " % runtime.user if runtime.user else "") + problem)
        if not same:   # the last person's shells end with their turn, in their record; none opens meanwhile
            shells.close_all("its person signed out", hold=True)
        try:
            switch_to(account, password, same)
        finally:
            shells.resume()

    def switch_to(account: Dict[str, Any], password: str, same: bool) -> None:
        """sign_in's change itself: this person's settings and keys, data folder and record, chats and sign-ins."""
        cipher = cipher_for(password, account)
        hub.use(None)   # until this person's things are all in place
        settings.use(accounts.settings_path(account), cipher)
        data_dir, problem = data_folder_for(settings, home, accounts.data_dir(account))
        if not same:
            try:
                runtime.use_user(account["name"], data_dir, problem)
            except RuntimeError:
                settings.use(None)
                raise
        store.use(accounts.chats_dir(account))
        signin.use(accounts.dir(account), cipher)
        if providers is None:
            agent.providers = make_providers(settings, signin)
        configure_notifications()
        configure_literature()
        session["user"] = account
        hub.use(accounts.dir(account), account["name"])
        relay_wake()

    def sign_out() -> None:
        """Nobody is signed in: the portal waits for the next person. A plan or queue still running goes on and is
        recorded as its person's; Kelvin turns to nobody's record when it ends (or at the next sign-in). Their shells
        in the Terminal end first, so the record that says so is theirs."""
        agent.stop()   # a chat still answering ends with its person
        shells.close_all("its person signed out", hold=True)
        session["user"] = None
        shells.resume()   # nobody is signed in: none opens now
        relay_wake()
        hub.use(None)
        settings.use(None)
        signin.use(nobody)
        if providers is None:
            agent.providers = make_providers(settings, signin)
        try:
            runtime.use_user(None, nobody)
            configure_notifications()
        except RuntimeError:
            pass   # their run goes on, with their notifications

    async def session_view(request: Request) -> Response:
        """GET: who is signed in, and who can. POST {name, password}: sign in (or change person).
        DELETE: sign out."""
        if accounts is None:
            return JSONResponse(session_data())
        if request.method == "DELETE":
            if session["user"] is not None:
                await asyncio.to_thread(sign_out)
            return JSONResponse(session_data())
        if request.method == "POST":
            body = await request.json()
            if central_on():
                return await central_call(central_sign_in, str(body.get("email") or ""),
                                          str(body.get("password") or ""),
                                          body.get("link") if body.get("link") is not None else None,
                                          str(body.get("link_password") or ""), str(body.get("old_password") or ""))
            try:
                account = await asyncio.to_thread(accounts.verify, str(body.get("name") or ""),
                                                  str(body.get("password") or ""))
            except ValueError as e:
                await asyncio.sleep(1)   # no fast guessing
                return error(401, str(e))
            try:
                await asyncio.to_thread(sign_in, account, str(body.get("password") or ""))
            except (RuntimeError, OSError) as e:
                return error(409, str(e))
        return JSONResponse(session_data())

    async def accounts_view(request: Request) -> Response:
        """POST {name, password}: a new account, signed in at once. Anyone at the computer can make one; the first
        takes over what Kelvin kept before accounts (chats, runs, keys)."""
        if accounts is None:
            return error(404, "Kelvin runs without accounts here.")
        problem = running_for()
        if problem:
            return error(409, problem)
        body = await request.json()
        password = str(body.get("password") or "")
        if central_on():   # a central Kelvin account, made on the hub, then signed in here
            email = str(body.get("email") or "")
            try:
                answer = await asyncio.to_thread(central.Central(hub_address()).register, str(body.get("name") or ""),
                                                 email, password, body.get("consent") is True,
                                                 settings.installation_id())
            except central.Unreachable as e:
                return error(503, str(e))
            except central.CentralError as e:
                if isinstance(e.body, dict) and e.body.get("registered"):   # the hub wants the email confirmed first
                    return JSONResponse(dict(session_data(), registered=True, message=str(e)))
                return error(e.status if e.status in (400, 429) else 400, str(e))
            return await central_call(central_sign_in, email, password,
                                      body.get("link") if body.get("link") is not None else None,
                                      str(body.get("link_password") or ""), "", answer)
        first = not accounts.list()
        try:
            account = await asyncio.to_thread(accounts.create, str(body.get("name") or ""), password,
                                              first and has_legacy(home))
        except ValueError as e:
            return error(400, str(e))
        if first:
            settings.adopt(accounts.settings_path(account))
        try:
            await asyncio.to_thread(sign_in, account, password)
        except (RuntimeError, OSError) as e:
            return error(409, str(e))
        settings._save()   # keys taken over from before accounts are encrypted now, if there is a password
        return JSONResponse(session_data())

    def check_removal(account: Dict[str, Any], password: str, everywhere: bool) -> None:
        """Whoever takes a person off this computer knows their password: the one this computer knows for them, or
        with everywhere, the hub's, which then deletes their Kelvin account."""
        if not everywhere:
            accounts.verify(account["name"], password)
        elif not account.get("email") or not central_on():
            raise ValueError("%s has no Kelvin account here, only an account on this computer." % account["name"])
        else:
            central.Central(hub_address()).delete_account(account["email"], password)

    def remove_person(account: Dict[str, Any], password: str, everywhere: bool) -> Dict[str, List[str]]:
        """Off this computer as uninstalling would take them (uninstall.remove_person): their settings and API keys,
        ChatGPT sign-in, chats, projects and memory go; their measurements stay."""
        from ..uninstall import remove_person as wipe
        had = runtime.roles.all().get(account["name"])   # their role in the lab goes with them (accounts.LabRoles)
        gone = accounts.forget(account["name"])
        report = wipe(accounts.dir(gone), accounts.chats_dir(gone), cipher_for(password, gone))
        runtime.gate.log.write("account_removed", user=gone["name"], kelvin_account_deleted=everywhere,
                               **({"role": had} if had else {}))
        if had:
            runtime.audit_event("lab roles: %s's role (%s) went with their account" % (gone["name"], had),
                                "human (portal)", "", False, roles=runtime.roles.all())
        return report

    async def removal(account: Dict[str, Any], body: Dict[str, Any]) -> Response:
        """Take someone off this computer (DELETE /api/account, or before signing in, POST /api/accounts/remove):
        {password, everywhere}. everywhere: their Kelvin account on the hub is deleted too."""
        busy = running_for()
        if busy:
            return error(409, busy)
        everywhere = body.get("everywhere") is True
        password = str(body.get("password") or "")
        try:
            await asyncio.to_thread(check_removal, account, password, everywhere)
        except central.CentralError as e:
            if e.status in (401, 429):
                await asyncio.sleep(1)
            return error(e.status if e.status in (401, 403, 404, 429) else 400, str(e))
        except central.Unreachable as e:
            return error(503, "%s Remove it from this computer only, or try again later." % e)
        except ValueError as e:   # not the password this computer knows
            await asyncio.sleep(1)
            return error(401, str(e))
        user = session["user"]
        if user is not None and user["name"].lower() == account["name"].lower():
            await asyncio.to_thread(sign_out)
        report = await asyncio.to_thread(remove_person, account, password, everywhere)
        return JSONResponse(dict(session_data(), removed=account["name"], everywhere=everywhere,
                                 kept=report["kept"], failed=report["failed"]))

    async def accounts_remove(request: Request) -> Response:
        """Before anyone signs in: take someone off this computer with their password, and with everywhere, delete
        their Kelvin account too."""
        if accounts is None:
            return error(404, "Kelvin runs without accounts here.")
        if session["user"] is not None:
            return error(409, "Someone is signed in: people are removed on the sign-in screen, or in their own "
                              "Settings.")
        body = await request.json()
        try:
            account = accounts.find(str(body.get("name") or ""))
        except KeyError:
            return error(404, "There is no %s on this computer." % str(body.get("name") or "such account"))
        return await removal(account, body)

    async def account_view(request: Request) -> Response:
        """POST {old, new}: change (or set, or remove) the signed-in person's password; their keys are encrypted
        again with it. DELETE {password, everywhere}: take them off this computer (their measurements stay) and sign
        out; with everywhere, their Kelvin account on the hub is deleted too."""
        user = session["user"]
        if accounts is None or user is None:
            return error(404, "Nobody is signed in.")
        body = await request.json()
        if request.method == "DELETE":
            try:
                return await removal(accounts.find(user["name"]), body)
            except KeyError:
                return error(404, "Nobody is signed in.")
        if user.get("email") and central_on():
            return await asyncio.to_thread(central_password, user, str(body.get("old") or ""),
                                           str(body.get("new") or ""))
        new = str(body.get("new") or "")
        try:
            account = await asyncio.to_thread(accounts.change_password, user["name"], str(body.get("old") or ""), new)
        except ValueError as e:
            await asyncio.sleep(1)
            return error(400, str(e))
        session["user"] = account
        cipher = cipher_for(new, account)
        settings.cipher = cipher
        settings._save()
        signin.cipher = cipher
        if signin.data:
            signin._save()
        return JSONResponse(session_data())

    def central_password(user: Dict[str, Any], old: str, new: str) -> Response:
        """Change a central account's password on the hub, then here: the verifier, and the keys re-sealed with it."""
        token = settings.get("account_token")
        if not token:
            return error(409, "Sign in once while Kelvin can reach the hub, then change your password.")
        try:
            central.Central(hub_address()).change_password(token, old, new)
        except central.Unreachable as e:
            return error(503, "%s Your password can only change while Kelvin reaches the hub." % e)
        except central.CentralError as e:
            return error(400 if e.status not in (401, 429) else e.status, str(e))
        from .settings import reseal
        before = cipher_for(old, user)
        account = accounts.set_verifier(user["name"], new)
        session["user"] = account
        cipher = cipher_for(new, account)
        settings._save()   # what is in memory first, then the files re-sealed with the new password
        reseal(accounts.dir(account), before, cipher)
        settings.use(accounts.settings_path(account), cipher)
        signin.use(accounts.dir(account), cipher)
        return JSONResponse(session_data())

    async def account_rekey(request: Request) -> Response:
        """POST {old}: the signed-in person's keys still sealed with a password from before (changed on another
        computer, or reset by mail) are sealed again with the current one."""
        user = session["user"]
        if accounts is None or user is None:
            return error(404, "Nobody is signed in.")
        old = str((await request.json()).get("old") or "")
        if not old:
            return error(400, "Give your old password.")
        if accounts.matches(user["name"], old):
            return error(400, "That is your password now; give the one from before.")

        def turn() -> int:
            from .settings import reseal
            settings._save()   # everything readable now is sealed with the current password first
            if signin.data:
                signin._save()
            n = reseal(accounts.dir(user), cipher_for(old, user), settings.cipher)
            settings.use(accounts.settings_path(user), settings.cipher)
            signin.use(accounts.dir(user), settings.cipher)
            return n

        n = await asyncio.to_thread(turn)
        if not n:
            await asyncio.sleep(1)   # no fast guessing
        return JSONResponse(dict(session_data(), rekeyed=n))

    async def claude_code_view(request: Request) -> Response:
        """Claude Code bridge (temporary): is it part of this Kelvin, is `claude` here, and is it signed in?"""
        from .. import claudecode
        if not claudecode.enabled():
            return JSONResponse({"enabled": False})
        cli = claudecode.find_cli(settings.get("claude_code_path") or "")
        state = await asyncio.to_thread(claudecode.status, claudecode.command(cli)) if cli else {"signed_in": False}
        return JSONResponse(dict(state, enabled=True, cli=cli, on=settings.get("claude_code") != "off",
                                 active="claudecode" in agent.providers, operating=runtime.operating))

    # ------------------------------------------------------------------ keeping Kelvin up to date (updater.py)

    async def update_loop() -> None:
        await asyncio.sleep(20)
        while True:
            if settings.updates != "off":
                try:
                    await asyncio.to_thread(updater.run_once, settings.updates)
                except Exception:   # never let one bad check end the checking
                    setup_log.exception("update check")
            await asyncio.sleep(12 * 3600)

    async def update_view(request: Request) -> Response:
        """GET: is there a newer Kelvin? POST {op: check}: look now (and download it in automatic mode).
        POST {op: install}: install the downloaded update now; Kelvin closes and starts again."""
        from .. import updater as updates
        if request.method == "POST":
            if updater is None:
                return error(404, "This Kelvin runs from source; update it with git.")
            op = str((await request.json()).get("op") or "")
            if op == "check":
                await asyncio.to_thread(updater.run_once, settings.updates if settings.updates != "off" else "ask")
            elif op == "download":
                found = await asyncio.to_thread(updater.check)
                if found["state"] == "available":
                    try:
                        await asyncio.to_thread(updater.download)
                    except updates.UpdateError as e:
                        return error(502, str(e))
            elif op == "install":
                problem = running_for() or (("Claude is operating the computer.") if runtime.operating else None)
                if problem:
                    return error(409, "Not now: " + problem)
                try:
                    updater.install(os.getpid(), relaunch=True)
                except updates.UpdateError as e:
                    return error(409, str(e))
                if on_exit is not None:   # close Kelvin; the installer waits for that, then starts it again
                    asyncio.get_running_loop().call_later(0.8, on_exit)
            else:
                return error(400, "unknown update operation %r" % op)
        return JSONResponse(updates.view(updater, settings.updates))

    # ------------------------------------------------------------------ the instrument collection (collection.py)

    async def collection_loop() -> None:
        """Keep the collection's copy here up to date while it is switched on: soon after start, twice a day, and at
        once when a person switches it on."""
        wake = loop_ref["collection"]
        try:
            await asyncio.wait_for(wake.wait(), 30)
        except asyncio.TimeoutError:
            pass
        while True:
            wake.clear()
            if collection_on() is not None:
                try:
                    await asyncio.to_thread(sync_collection)
                except Exception:   # never let one bad update end the updating
                    setup_log.exception("instrument collection")
            try:
                await asyncio.wait_for(wake.wait(), COLLECTION_EVERY)
            except asyncio.TimeoutError:
                pass

    async def collection_view(request: Request) -> Response:
        """GET: where the collection's copy here is from and what it holds. POST {op: sync}: look for a newer one
        now (only while it is switched on: switched off, Kelvin does not go to the network for it)."""
        if request.method == "POST":
            if collection_on() is None:
                return error(409, "The instrument collection is switched off in Settings: anyone at this computer "
                                  "switches it on there (Settings, Instruments; no PIN needed).")
            if str((await request.json()).get("op") or "") != "sync":
                return error(400, "unknown collection operation")
            await asyncio.to_thread(sync_collection)
        return JSONResponse(dict(await asyncio.to_thread(collection.status), on=collection_on() is not None))

    async def lab_log(request: Request) -> Response:
        """The lab's instrument log: the latest events of everyone who used these instruments, with their names."""
        path = home / "instrument-log.jsonl"
        from .. import provenance
        from ..agent.runtime import tail_events
        n = max(1, min(int(request.query_params.get("n") or 50), 500))
        # each person's lines one per decision (a run's steps one line), read from a few times as many events
        events = await asyncio.to_thread(lambda: tail_events(path, n * 8) if path.exists() else [])   # never on the loop
        out = [{"user": g[0].get("user") or "", "wall": g[0].get("wall", ""), "text": text}
               for g, text in provenance.window_lines(events)]
        return JSONResponse({"events": out[::-1][:n]})

    async def quit_app(request: Request) -> Response:
        if on_quit is None:
            return error(404, "not found")
        agent.stop()
        on_quit()
        return JSONResponse({"ok": True})

    async def bus_clear(request: Request) -> Response:
        """POST {bus}: a person's Clear the bus, from a hung GPIB bus's alarm (runtime.clear_bus)."""
        body = await request.json()
        said = await asyncio.to_thread(runtime.clear_bus, str(body.get("bus") or "GPIB0"), person(request))
        return JSONResponse({"said": said})

    async def show_app(request: Request) -> Response:
        """Kelvin was started again on this computer: this one comes forward instead (desktop._one_kelvin)."""
        if on_show is None:
            return error(404, "not found")
        on_show()
        return JSONResponse({"ok": True})

    def suggested_folder(project: Optional[str]) -> str:
        """Where a new chat saves its runs unless the person picks another folder: the folder its project's chats
        last chose, else the one this person last chose, else the data folder's runs."""
        if project:
            try:
                chosen = store.project(project).get("folder")
            except KeyError:
                chosen = None
            if chosen:
                return str(chosen)
        return settings.get("last_folder") or str(runtime.data_dir / "runs")

    def keep_folder(path: Optional[str], project: Optional[str]) -> None:
        """A folder the person chose: their next new chat (in this project) starts there. None: the data folder.
        KeyError: no such project (deleted in another tab, or on the phone), and nothing is kept."""
        if project:
            store.set_folder(project, path)
        settings.remember_folder(path)

    def chat_folder(raw: Any) -> str:
        """A folder a person chose for a chat's runs and files, checked: not in Kelvin's own folder (the lab config,
        settings, accounts, cards and everyone's chats, which a chat's file tools never reach: folderfiles.off_limits),
        and Kelvin can write there."""
        from .. import folderfiles
        text = str(raw or "").strip()
        given = Path(text).expanduser()
        if text and given.is_absolute():
            why = folderfiles.off_limits(given.resolve(), [home, store.root])
            if why:
                raise ValueError(why)
        return str(writable_folder(text))

    async def new_chat_folder(body: Dict[str, Any], project: Optional[str]) -> Optional[str]:
        """The folder a new chat saves its runs in: the one the person picked (checked: a problem is theirs to
        see), else the suggested one if Kelvin can write there now (a drive that is away: the data folder)."""
        picked = str(body.get("folder") or "").strip()
        if picked:
            return await asyncio.to_thread(chat_folder, picked)
        suggested = suggested_folder(project)
        if Path(suggested) == runtime.data_dir / "runs":
            return None
        try:
            return await asyncio.to_thread(chat_folder, suggested)
        except ValueError:
            return None

    async def chats(request: Request) -> Response:
        if request.method == "POST":
            body = await request.json()
            project = body.get("project") or None
            if str(body.get("folder") or "").strip() and (request.scope.get("kelvin") or {}).get("device") is not None:
                return error(403, PHONE_FOLDER)
            try:
                folder = await new_chat_folder(body, project)
                chat = await asyncio.to_thread(store.create, str(body.get("model") or ""), project,
                                               bool(body.get("incognito")))
            except KeyError as e:
                return error(404, e.args[0])
            except ValueError as e:
                return error(400, str(e))
            if folder:
                chat["folder"] = folder
                await asyncio.to_thread(store.save, chat)
                keep_folder(folder, chat.get("project"))
            return JSONResponse(dict(chat, folder=folder or str(runtime.data_dir / "runs"), own_folder=bool(folder)))
        # the chats' files are read and written off the server's loop: one Windows says is in use is tried again for
        # up to 2 s (ChatStore._again), and Stop and the polls waited meanwhile
        return JSONResponse(await asyncio.to_thread(store.list))

    def forget_chat(chat_id: str) -> None:
        """A chat deleted: its file and media, and the Claude Code sessions the bridge kept for its answers (Claude
        Code bridge)."""
        from .providers import claudecode_native
        try:
            sessions = claudecode_native.sessions_of(store.load(chat_id).get("messages"))
        except (KeyError, ValueError, OSError):
            sessions = []
        store.delete(chat_id)
        if sessions:
            claudecode_native.forget(sessions)

    async def chat(request: Request) -> Response:
        chat_id = request.path_params["chat_id"]
        try:
            if request.method == "DELETE":
                if agent.answering(chat_id):
                    return error(409, "This conversation is still running.")
                await asyncio.to_thread(forget_chat, chat_id)
                agent.waker.cancel(chat_id)
                return JSONResponse({"ok": True})
            data = await asyncio.to_thread(store.load, chat_id)
            if request.method == "PATCH":
                body = await request.json()
                title = str(body.get("title") or "").strip()[:80]
                if "folder" in body and (request.scope.get("kelvin") or {}).get("device") is not None:
                    return error(403, PHONE_FOLDER)
                if title and agent.answering(chat_id):
                    return error(409, "Rename it when the current answer is done.")
                folder: Optional[str] = None   # "": the data folder again
                if "folder" in body:   # where its runs go: a folder the person chose, or null for the data folder
                    if agent.answering(chat_id):
                        return error(409, "Change the folder when the current answer is done.")
                    if runtime.operating:   # a person's choice, like the data folder
                        return error(423, "Claude is operating this computer, so the chat's folder is locked until "
                                          "it finishes. Press Stop to end it.")
                    raw = str(body.get("folder") or "").strip()   # checked first: a network folder takes its time
                    folder = await asyncio.to_thread(chat_folder, raw) if raw else ""
                if "project" in body:  # file it under a project, or null to take it out
                    store.assign(chat_id, body["project"] or None)
                if title or folder is not None:
                    try:   # read again and written with no turn between: a turn that ran meanwhile stays
                        with agent.holding(chat_id):
                            data = await asyncio.to_thread(store.load, chat_id)
                            if title:
                                data["title"] = title
                            if folder:
                                data["folder"] = folder
                            elif folder is not None:
                                data.pop("folder", None)
                            await asyncio.to_thread(store.save, data)
                    except Busy:
                        return error(409, "%s when the current answer is done." % (
                            "Rename it" if title else "Change the folder"))
                    if folder:
                        keep_folder(folder, store.project_of(chat_id))
            out = dict(data, messages=[shown(m) for m in data["messages"]])
            out.pop("frame", None)   # the prompt and tools as the chat's model got them (agent.py): the model's only
            out["folder"] = data.get("folder") or str(runtime.data_dir / "runs")   # where its runs go
            out["own_folder"] = bool(data.get("folder"))
            out["project"] = store.project_of(chat_id)  # the browser never needs provider-internal state
            out["rules"] = agent.chat_rules(data)
            return JSONResponse(out)
        except KeyError as e:
            return error(404, e.args[0])
        except ValueError as e:
            return error(400, str(e))

    async def projects(request: Request) -> Response:
        if request.method == "POST":
            try:
                return JSONResponse(store.create_project((await request.json()).get("name")))
            except ValueError as e:
                return error(400, str(e))
        return JSONResponse(store.projects())

    async def project(request: Request) -> Response:
        """One project with its memory (instructions and notes). PATCH takes a new name, new instructions, rules,
        or whether it is shared on the Kelvin hub."""
        project_id = request.path_params["project_id"]
        try:
            if request.method == "DELETE":
                store.delete_project(project_id)  # its memory goes with it
                return JSONResponse({"ok": True})
            if request.method == "PATCH":
                body = await request.json()
                if "name" in body:
                    store.rename_project(project_id, body["name"])
                if "instructions" in body:
                    store.set_instructions(project_id, body["instructions"])
                if "rules" in body:
                    named = (body["rules"] or {}).get("providers") if isinstance(body["rules"], dict) else None
                    known = set(rulebook.PROVIDERS) | {s["id"] for s in settings.services} | {"chatgpt"}
                    strange = [p for p in named or [] if p not in known]
                    if strange:
                        return error(400, "no model service called %s" % ", ".join(map(str, strange)))
                    store.set_rules(project_id, body["rules"])
                if "sharing" in body:   # on the Kelvin hub: "" (shared), "unpublished" or "confidential"
                    store.set_sharing(project_id, body["sharing"])
            return JSONResponse(store.project(project_id))
        except KeyError as e:
            return error(404, e.args[0])
        except ValueError as e:
            return error(400, str(e))

    # ------------------------------------------------------------------ devices (samples) and master reports

    def project_key(request: Request) -> Optional[str]:
        pid = request.path_params["project_id"]
        return None if pid == "general" else pid

    async def devices_view(request: Request) -> Response:
        """GET: a project's devices ("general" for work outside projects). POST {name, material, description}."""
        pid = project_key(request)
        try:
            if request.method == "POST":
                body = await request.json()
                store.add_device(pid, body.get("name"), body.get("material") or "", body.get("description") or "")
            folder = runtime.project_folder(pid)
            master = [folder.name + "/" + p.name for p in sorted(folder.glob("*_master.*"))] if folder.is_dir() else []
            return JSONResponse({"devices": store.devices(pid), "summary": store.summary_of(pid),
                                 "folder": folder.name, "master": master})
        except KeyError as e:
            return error(404, e.args[0])
        except ValueError as e:
            return error(400, str(e))

    async def device_view(request: Request) -> Response:
        """PATCH {name, material, description, retired, protection}. protection is a person's (no agent tool
        reaches it): the device's limits and gates (protection.py), checked against this lab ({} lifts it). If the
        device is mounted it holds at once, and its caps are written into the instruments ("caps")."""
        try:
            body = await request.json()
            fields = {k: body.get(k) for k in ("name", "material", "description", "retired")}
            if "protection" in body:
                fields["protection"] = protection.normalize(body.get("protection"), runtime.lab)
                was = next((d.get("protection") for d in store.devices(project_key(request))
                            if d["id"] == request.path_params["device_id"]), None) or {}
                if was and fields["protection"] != was:   # lifting or changing a protection: the owner's, when set
                    refused = needs_owner(body, "Lifting or changing a device's protection")
                    if refused:
                        return refused
            d = store.update_device(project_key(request), request.path_params["device_id"], **fields)
            if "protection" not in body:
                return JSONResponse(d)
            caps = await asyncio.to_thread(runtime.protect, d, "human (portal)")
            return JSONResponse(dict(d, caps=caps,
                                     protection_lines=protection.summary(d.get("protection") or {}, runtime.lab)))
        except KeyError as e:
            return error(404, e.args[0])
        except ValueError as e:
            return error(400, str(e))

    async def protection_view(request: Request) -> Response:
        """What a device's protection can name in this lab: its drives (with a source's leakage reading) and the
        dielectrics Kelvin has a rule for."""
        return JSONResponse(protection.options(runtime.lab))

    async def hands_view(request: Request) -> Response:
        """POST {on: true}: a person's hands are on the sample (connecting it, rewiring, a breakout box): what runs
        stops, every drive that reaches the sample goes to safe, and stays there until a person unlocks.
        POST {on: false, project, device}: done; with device, that sample is mounted first ("" for none).
        People only: no agent tool reaches this. A watch-only phone can lock, never unlock."""
        body = await request.json()
        k = request.scope.get("kelvin") or {}
        by = "human (phone %s)" % k["device"].get("name") if k.get("device") else "human (portal)"
        page = str(body.get("page") or "")[:64] or None   # the portal's browser tab: its session, for the unlock
        lines: List[str] = []
        if body.get("restore") is True or body.get("keep") is True:
            # what the last lock set to safe: offered back, never restored by itself. Set them back is a person's own
            # set of each, through the gate (a card where it drives harder), on a thread of its own: the cards it
            # asks wait for their answers in the Lab panel, never this request
            if role_of(request) == "watch":
                return error(403, "This phone can watch, not change settings. Use the Kelvin computer.")
            if body.get("keep") is True:
                await asyncio.to_thread(runtime.keep_at_safe, by)
                return JSONResponse({"restore_offer": runtime.restore_offer_view(), "lines": []})
            keys = [str(x) for x in body.get("keys")] if isinstance(body.get("keys"), list) else None
            offered = [o["key"] for o in runtime.restore_offer_view() if keys is None or o["key"] in keys]
            if offered and runtime.restoring():   # pressed again while its cards wait: said, never asked twice
                return JSONResponse({"restoring": [], "lines": ["Set them back is still asking: answer its cards in "
                                                                "the Lab panel"]})
            if offered:
                threading.Thread(target=runtime.restore_after_hands, args=(by, offered), daemon=True,
                                 name="kelvin-hands-restore").start()
            return JSONResponse({"restoring": offered, "lines": []})
        if body.get("on") is True:   # it only makes the lab safer: never behind other work for a shared thread
            lines = await own_thread(runtime.hands_on, by, page)
        else:
            if role_of(request) == "watch":
                return error(403, "This phone can lock, not unlock. Unlock on the Kelvin computer.")
            why = runtime.unlock_refusal(by, body.get("pin"), page)   # before anything changes (a mount), as hands_off
            if why:
                return pin_refused(why)
            m = runtime.sample_held()   # unlocking with another sample takes a protected one out, as Mount does
            swap = "device" in body and m.get("protection") and body.get("device") not in (m.get("device"),
                                                                                         m.get("device_name"))
            # before anything changes; the unlock's own PIN was asked above (may_unlock: not of whoever locked it)
            refused = needs_owner(body, "Taking out a protected device") if swap else None
            if refused:
                return refused
            if "device" in body and role_of(request) == "owner":
                pid = body.get("project") or None
                try:
                    if body.get("device"):
                        lines += (await asyncio.to_thread(runtime.mount, pid, store.find_device(pid, body["device"]),
                                                          by)).get("caps") or []
                    else:
                        await asyncio.to_thread(runtime.unmount, by)
                except KeyError as e:
                    return error(404, e.args[0])
            try:
                lines += await own_thread(runtime.hands_off, by, body.get("pin"), page)
            except PermissionError as e:   # the lab owner's PIN (accounts.OwnerPin), the owner named to ask
                return pin_refused(str(e))
        runtime.save_hands()
        return JSONResponse({"hands_on": runtime.hands_view(), "lines": lines, "mounted": runtime.mounted_view()})

    async def summary_view(request: Request) -> Response:
        """PUT {text}: the words that open the project's master report (empty: Kelvin's summary from the data).
        POST {model}: a model writes it from the project's scans and notes, if the project's rules allow that model."""
        pid = project_key(request)
        try:
            body = await request.json()
            if request.method == "PUT":
                store.set_summary(pid, body.get("text") or "")
                return JSONResponse({"summary": store.summary_of(pid)})
            key = str(body.get("model") or settings.get("default_model") or "")
            if not key:
                return error(400, "Choose a model this project's rules allow.")
            why = agent.not_for_project(store.project(pid) if pid else None, key)   # its rules, and never through
            if why:                                                                # the hub for confidential work
                return error(400, why)
            provider, model_id = agent.provider_for(key)
            prompt = await asyncio.to_thread(summary_prompt, pid, key)
            try:
                text = await asyncio.wait_for(review.ask(provider, model_id, SUMMARY_SYSTEM, prompt), 180)
            except asyncio.TimeoutError:
                return error(504, "The model did not answer within 3 minutes.")
            except Exception as e:   # its service said no: in the service's words, never a key
                return error(502, "The model could not write it: %s" % agent.failure(key, e))
            store.set_summary(pid, text.strip())
            return JSONResponse({"summary": store.summary_of(pid), "model": key})
        except KeyError as e:
            return error(404, e.args[0])
        except ValueError as e:
            return error(400, str(e))

    def summary_prompt(pid: Optional[str], key: str = "") -> str:
        """What a model writes the master report's opening from: the project's devices, notes and scans; for model
        key, only the scans it may see (the General workspace's: never an incognito chat's, nor unshared work)."""
        from ..reports import kinds
        info = agent.project_info(pid)
        owners = runtime._run_owners()

        def allows(marks: Dict[str, Any]) -> bool:
            rules = rulebook.merge(*[r for r in marks.get("rules") or [] if r])
            return not agent.not_for_project({"rules": rules, "confidential": marks.get("confidential")}, key)
        with runtime.viewing(Viewer(project=pid, allows=allows) if key else None):
            ds = [d for d in runtime._digests() if owners.get(d.run_id) == pid
                  and runtime.may_see(runtime._run_marks(runtime.runs / d.run_id))]
        lines = ["Project: %s" % info["name"],
                 "Devices: " + ("; ".join("%s (%s) %s" % (d["name"], d.get("material") or "", d.get("description") or "")
                                          for d in info["devices"]) or "none")]
        lines += ["Note (%s): %s" % (k, t) for k, t in info["notes"]]
        for d in sorted(ds, key=lambda d: d.started)[-60:]:
            lines.append("%s %s%s [%s]: %s %s" % (d.day, d.plan, " on " + d.device_name if d.device_name else "",
                                                   d.status, kinds._first_sentence(d.assessment), d.key_result()))
        return "\n".join(lines)

    async def mount_view(request: Request) -> Response:
        """GET: the mounted sample and every project's devices to choose from. POST {project, device} mounts one
        (a person's choice); POST {} records that nothing is mounted. watches: the watches made for the sample taken
        out, which ended with it, in words."""
        caps: List[str] = []
        ended: List[str] = []
        if request.method == "POST":
            body = await request.json()
            pid = body.get("project") or None
            if runtime.sample_held().get("protection"):   # taking out a protected device lifts its protection
                refused = needs_owner(body, "Taking out a protected device")
                if refused:
                    return refused
            try:
                if body.get("device"):
                    m = await asyncio.to_thread(runtime.mount, pid, store.find_device(pid, body["device"]), "human")
                    caps, ended = m.get("caps") or [], m.get("watches") or []
                else:
                    ended = await asyncio.to_thread(runtime.unmount, "human") or []
            except KeyError as e:
                return error(404, e.args[0])
        choices = [{"project": None, "name": "General", "devices": store.devices(None)}] + \
            [{"project": p["id"], "name": p["name"], "devices": p.get("devices") or []} for p in store.projects()]
        return JSONResponse({"mounted": runtime.mounted_view(), "choices": choices, "caps": caps,
                             "hands_on": runtime.hands_view(), "watches": ended})

    async def reports_tree(request: Request) -> Response:
        return JSONResponse(dict(await asyncio.to_thread(runtime.reports_tree), folder=str(runtime.reports_dir)))

    async def reports_open_folder(request: Request) -> Response:
        runtime.reports_dir.mkdir(parents=True, exist_ok=True)
        try:
            open_path(runtime.reports_dir)
        except OSError as e:
            return error(500, "Could not open it: %s" % e)
        return JSONResponse({"ok": True})

    async def reports_refresh(request: Request) -> Response:
        """POST {project}: rewrite a project's master and device reports now ("general" or none: General)."""
        body = await request.json()
        pid = body.get("project")
        pid = None if pid in (None, "", "general") else str(pid)
        try:
            written = await asyncio.to_thread(runtime.refresh_reports, [pid])
        except Exception as e:
            return error(500, "Could not write the reports: %s" % e)
        return JSONResponse({"written": written})

    async def paper(request: Request) -> Response:
        try:
            store.delete_paper(request.path_params["project_id"], request.path_params["paper_id"])
        except KeyError as e:
            return error(404, e.args[0])
        return JSONResponse({"ok": True})

    async def note(request: Request) -> Response:
        try:
            store.delete_note(request.path_params["project_id"], request.path_params["note_id"])
        except KeyError as e:
            return error(404, e.args[0])
        return JSONResponse({"ok": True})

    async def memory_view(request: Request) -> Response:
        """The user's global memory: instructions, the notes Kelvin kept for every conversation, and whether it
        may keep new ones. Project memory is under /api/projects/{id}."""
        return JSONResponse({"instructions": settings.get("instructions") or "", "learn": settings.learning,
                             "notes": store.global_notes()})

    async def know_view(request: Request) -> Response:
        """Skills and recipes (skills.py). ?scope=global: Kelvin's own and the person's; ?scope=<project id>: the
        project's."""
        scope = request.query_params.get("scope") or "global"
        if scope == "global":
            items = [i for i in agent.know.items() if i.scope in ("kelvin", "global")]
        else:
            try:
                store.project(scope)
            except KeyError as e:
                return error(404, e.args[0])
            items = [i for i in agent.know.items(scope, own=False) if i.scope == scope]
        return JSONResponse({"items": [i.view() for i in items]})

    async def know_item(request: Request) -> Response:
        """DELETE a skill or recipe the person kept (Kelvin's own stay). POST {enabled}: offer it to Kelvin, or no
        longer (it stays kept; Kelvin's own can be switched off too)."""
        p = request.path_params
        try:
            if request.method == "POST":
                agent.know.switch(p["kind"], p["scope"], p["name"], bool((await request.json()).get("enabled")))
                return JSONResponse({"ok": True})
            gone = agent.know.delete(p["kind"], p["scope"], p["name"])
        except KeyError as e:
            return error(404, e.args[0])
        return JSONResponse({"ok": gone}, status_code=200 if gone else 404)

    async def know_menu(request: Request) -> Response:
        """The skills and recipes a chat (in ?project=) can start with /name: the ones switched on."""
        project = request.query_params.get("project") or None
        items = [i for i in agent.know.items(project, request.query_params.get("incognito") == "1") if i.enabled]
        return JSONResponse({"items": [{"kind": i.kind, "name": i.name, "description": i.description}
                                       for i in sorted(items, key=lambda i: i.name)]})

    async def skill_import(request: Request) -> Response:
        """POST a skill packed as Claude's are (a .zip or .skill with SKILL.md, or a lone SKILL.md), the file's bytes
        (X-File-Name: its name): kept for every project (?scope=global) or a project's chats (?scope=<project id>).
        409 when there is one by its name (?replace=1 overwrites it)."""
        from urllib.parse import unquote
        scope = request.query_params.get("scope") or "global"
        data = await request.body()
        if not data:
            return error(400, "The file is empty.")
        if len(data) > ATTACH_MAX:
            return error(413, "Kelvin takes skills up to %d MB." % (ATTACH_MAX // 2 ** 20))
        try:
            if scope != "global":
                store.project(scope)
            item = await asyncio.to_thread(agent.know.import_skill, scope, data,
                                           unquote(request.headers.get("x-file-name", "")),
                                           request.query_params.get("replace") == "1")
        except KeyError as e:
            return error(404, e.args[0])
        except FileExistsError as e:
            return error(409, str(e))
        except ValueError as e:
            return error(400, str(e))
        runtime.gate.log.write("skill_added", by="human", skill=item.name, scope=scope, files=len(item.files))
        return JSONResponse(item.view())

    async def skill_export(request: Request) -> Response:
        """A skill as a .zip Claude takes (<name>/SKILL.md and its files), to download."""
        p = request.path_params
        try:
            name, data = await asyncio.to_thread(agent.know.export, p["scope"], p["name"])
        except KeyError as e:
            return error(404, e.args[0])
        return Response(data, media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="%s"' % name, "Cache-Control": "no-store"})

    async def memory_note(request: Request) -> Response:
        try:
            store.delete_global_note(request.path_params["note_id"])
        except KeyError as e:
            return error(404, e.args[0])
        return JSONResponse({"ok": True})

    # ------------------------------------------------------------------ Sign in with ChatGPT

    def rebuild_providers() -> None:
        if providers is None:
            agent.providers = make_providers(settings, signin)

    async def chatgpt_view(request: Request) -> Response:
        return JSONResponse(signin.status())

    async def chatgpt_signin(request: Request) -> Response:
        """Open OpenAI's sign-in page in the user's browser; it comes back to /auth/callback on this address."""
        port = request.url.port or 80
        try:
            url = signin.begin("http://127.0.0.1:%d/auth/callback" % port)
        except SignInError as e:
            return error(400, str(e))
        await asyncio.to_thread(open_url, url)
        return JSONResponse({"url": url})

    async def chatgpt_signout(request: Request) -> Response:
        confirmed = await asyncio.to_thread(signin.sign_out)
        rebuild_providers()
        return JSONResponse(dict(signin.status(), revoked=confirmed))

    async def chatgpt_welcomed(request: Request) -> Response:
        signin.mark_welcomed()
        return JSONResponse(signin.status())

    async def auth_callback(request: Request) -> Response:
        try:
            st = await asyncio.to_thread(signin.finish, dict(request.query_params))
        except SignInError as e:
            return HTMLResponse(_page("Kelvin could not sign in with ChatGPT", str(e)), status_code=400)
        rebuild_providers()
        if st["plan"]:
            text = "Signed in as %s. ChatGPT models in Kelvin now use your ChatGPT plan." % (st["email"] or "you")
        else:
            text = ("Signed in as %s, but plan usage was not allowed, so ChatGPT models are not available. Sign in "
                    "again from Kelvin's Settings and allow it." % (st["email"] or "you"))
        return HTMLResponse(_page("You're signed in to Kelvin with ChatGPT", text + " You can close this tab and go "
                                  "back to Kelvin."))

    # ------------------------------------------------------------------ the Kelvin hub (hubsync.py)

    async def hub_loop() -> None:
        """Share what changed every few minutes (switched off: take back what was shared), and at once after a sign-in
        or a change of the person's choice."""
        await asyncio.sleep(10)
        while True:
            hub.wake.clear()
            if hub.linked:
                try:
                    await asyncio.to_thread(hub.sync_once)
                except Exception:   # never let one bad sync end the syncing
                    setup_log.exception("hub sync")
            try:
                await asyncio.wait_for(hub.wake.wait(), HUB_EVERY)
            except asyncio.TimeoutError:
                pass

    async def hub_view(request: Request) -> Response:
        """Sharing on the person's hub: whether it is on, who they are there, what of theirs is there and the last
        sync. Never the token."""
        return JSONResponse(await asyncio.to_thread(hub.status))

    async def hub_terms(request: Request) -> Response:
        """The person agrees here in Kelvin to the Kelvin hub's terms in force (the sign-in screen, the notice when they
        change, Settings → Account), never on a page of the hub's they would sign in to: {version}, the version Kelvin
        showed them. The hub keeps it with their account through their sign-in's token, and Kelvin shares at once.
        409: the terms changed again ("terms": the ones in force now); 404: an older hub, which takes the agreement
        on its own page only ("terms".consent_url)."""
        try:
            body = await request.json()
        except ValueError:
            body = None
        version = str(body.get("version") or "").strip() if isinstance(body, dict) else ""
        if not version:
            return error(400, "send {version}: the version of the terms shown")
        token = settings.get("account_token") if central_on() else None
        if not token:
            return error(409, "Sign in with your Kelvin account to agree to the Kelvin hub's terms.")
        try:
            answer = await asyncio.to_thread(central.Central(hub_address()).agree, token, version)
        except central.Unreachable as e:
            return error(503, str(e))
        except central.CentralError as e:
            status = e.status if e.status in (401, 403, 404, 409) else 400
            return JSONResponse({"error": str(e), "terms": terms_of(hub_address(), e.body)}, status_code=status)
        hub.wait_for_terms(None)
        hub_wake()   # it shares now
        return JSONResponse({"agreed": str((answer or {}).get("agreed") or version)})

    async def hub_sync(request: Request) -> Response:
        """Sync now (switched off: take back now what was shared), and say how it went."""
        if not HUB_SHARING:
            return error(404, "Kelvin shares nothing on the Kelvin hub.")
        if not hub.linked:
            return error(409, "Sign in with your Kelvin account to share on the Kelvin hub.")
        await asyncio.to_thread(hub.sync_once)
        return JSONResponse(await asyncio.to_thread(hub.status, False))

    # ------------------------------------------------------------------ other model services

    async def services_view(request: Request) -> Response:
        """GET: the services set up, and the ones Kelvin knows. POST {preset, name, base_url, api_key, models}: add;
        "names" then says which of the models named it doesn't offer, with the nearest it does, or that it turned the
        key down when asked for its list (added all the same)."""
        from .services import presets_view
        added = None
        if request.method == "POST":
            if not edition.own_keys():
                return error(400, "This version of Kelvin uses models through your Kelvin account, not services of "
                                  "your own.")
            try:
                added = settings.add_service(await request.json())
            except ValueError as e:
                return error(400, str(e))
            if providers is None:
                agent.providers = make_providers(settings, signin)
        models = await agent.models()
        out = dict(defaults_of(models), services=settings.service_views(), presets=presets_view(), models=models)
        names = await names_not_offered(added["id"]) if added else ""
        return JSONResponse(dict(out, names=names) if names else out)

    async def names_not_offered(service_id: str) -> str:
        """What Settings says of the models named for a service that its own list lacks, each with the nearest it has,
        or why the service wouldn't give its list (the key turned down, as a chat would hear it): "" when it has them
        all, none was named, or it has no list to read (a gateway without one, or out of reach)."""
        from .agent import describe_error
        from .modelerrors import refused
        from .services import say_not_offered
        provider = agent.providers.get(service_id)
        check = getattr(provider, "not_offered", None)
        if check is None:
            return ""
        try:
            missing = await asyncio.wait_for(check(), 20)
        except Exception as e:
            if refused(e):   # the service said no to the key: Test and Add say so, never "Works"
                return describe_error(provider, e)
            log.info("the models named for %s weren't checked: %s", service_id, type(e).__name__)
            return ""   # nothing to check the names against: they stay as typed
        return say_not_offered(provider.label, missing) if missing else ""

    async def service_view(request: Request) -> Response:
        """DELETE: remove the service. PATCH {pictures: "on", "off" or "" (model by model)}: do its models see
        pictures."""
        try:
            if request.method == "PATCH":
                settings.service_pictures(request.path_params["service_id"], (await request.json()).get("pictures"))
            else:
                settings.remove_service(request.path_params["service_id"])
        except KeyError as e:
            return error(404, e.args[0])
        except (ValueError, AttributeError) as e:
            return error(400, str(e))
        if providers is None:
            agent.providers = make_providers(settings, signin)
        models = await agent.models()
        return JSONResponse(dict(defaults_of(models), services=settings.service_views(), models=models))

    async def service_test(request: Request) -> Response:
        """Ask the service for its models with the key it has, and whether it offers the ones named for it."""
        provider = agent.providers.get(request.path_params["service_id"])
        if provider is None:
            return error(404, "no service %r" % request.path_params["service_id"])
        try:
            models = await asyncio.wait_for(provider.models(), 30)
        except Exception as e:
            from .agent import describe_error
            return JSONResponse({"ok": False, "message": describe_error(provider, e)})
        names = await names_not_offered(request.path_params["service_id"])
        if names:
            return JSONResponse({"ok": False, "message": names})
        return JSONResponse({"ok": bool(models), "message": "%d models that Kelvin can use" % len(models) if models
                             else "it answered, but listed no model Kelvin can use; name them under Models"})

    # ------------------------------------------------------------------ the user's own instrument cards

    async def cards_view(request: Request) -> Response:
        """GET: the user's cards. POST {yaml, replace, why}: check and keep one (a person may set any status). A card
        that widens a limit, a safe value or a rate, or comes marked reviewed, against the card it replaces (Kelvin's
        own, for the lab's version of one), is the owner's, as a lab limit is: the PIN, and never a trainee's."""
        if request.method == "GET":
            await asyncio.to_thread(runtime.config_noticed)
            return JSONResponse({"cards": carddraft.user_cards(runtime.cards_dir, collection_ids(runtime.collection)),
                                 "folder": str(runtime.cards_dir), "kelvins": kelvins_cards()})
        body = await request.json()
        text = str(body.get("yaml") or "")
        new = carddraft.check(text)[0]
        if new is not None and runtime.cards_dir is not None:
            refused = None
            if config_widens("cards/" + carddraft.file_for(new.id), card_before(new.id), text):
                refused = needs_owner(body, "Widening a card's limits or marking it reviewed")
            if refused:
                return refused
        try:
            card, path, warnings = carddraft.save(runtime.cards_dir, text, kelvin_ids(runtime.collection), "human",
                                                  str(body.get("replace") or "") or None, bool(body.get("version")))
        except ValueError as e:
            return error(400, str(e))
        runtime.refresh_cards([card.id] + ([str(body["replace"])] if body.get("replace") else []))
        runtime.gate.log.write("card", by="human", card=card.id, status=card.status, file=path.name)
        await asyncio.to_thread(runtime.config_changed, "human (portal)",
                                " ".join(str(body.get("why") or "").split())[:300], "card")
        return JSONResponse({"id": card.id, "file": path.name, "status": card.status, "warnings": warnings,
                             "kelvins": card.id in builtin_ids(), "reconnect": sorted(
                                 n for n, i in runtime.lab.instruments.items() if i.card.id == card.id)})

    def card_before(card_id: str) -> Optional[str]:
        """The card a person's card of this id replaces, as text: the lab's own, else the one Kelvin uses for it
        (its own or the collection's); None for a new one."""
        path = runtime.cards_dir / carddraft.file_for(card_id)
        try:
            if path.exists():
                return path.read_text(encoding="utf-8")
            if card_id in runtime.lab.registry:
                return Path(runtime.lab.registry.get(card_id).source).read_text(encoding="utf-8")
        except (OSError, TypeError, UnicodeDecodeError):
            pass
        return None

    async def card_check(request: Request) -> Response:
        card, problems, warnings = carddraft.check(str((await request.json()).get("yaml") or ""))
        return JSONResponse({"id": card.id if card else None, "problems": problems, "warnings": warnings})

    def kelvins_cards() -> List[Dict[str, Any]]:
        """Kelvin's own cards the lab uses (not those it has its own version of): a person reviews a draft one for
        their lab here, or makes the lab's version of any of them."""
        reviewed = carddraft.builtin_reviews(runtime.cards_dir)
        mine = {c["id"] for c in carddraft.user_cards(runtime.cards_dir)}
        users: Dict[str, List[str]] = {}
        for name, inst in runtime.lab.instruments.items():
            users.setdefault(inst.card.id, []).append(name)
        out = []
        for card_id, names in sorted(users.items()):
            if card_id not in builtin_ids() or card_id in mine:
                continue
            card = runtime.lab.registry.get(card_id)
            try:
                text = Path(card.source).read_text(encoding="utf-8")
            except OSError:
                text = ""
            out.append({"id": card_id, "model": card.model, "status": card.status, "instruments": names,
                        "yaml": text, "problems": [], "warnings": [], "reviewable": card.status == "draft" or
                        card_id in reviewed})
        return out

    async def card_status(request: Request) -> Response:
        body = await request.json()
        card_id, status = str(body.get("id") or ""), str(body.get("status") or "")
        if status != "draft":   # marked reviewed: its outputs stop asking each time, the owner's call when set
            refused = needs_owner(body, "Marking a card reviewed")
            if refused:
                return refused
        try:
            if card_id in builtin_ids():   # one of Kelvin's own: reviewed for this lab, kept with its content
                card = runtime.lab.registry.get(card_id)
                carddraft.review_builtin(runtime.cards_dir, card, status, str(runtime.user or ""))
                card.status = status
            else:
                card = carddraft.set_status(runtime.cards_dir, card_id, status)
                runtime.lab.registry.put(card)
        except KeyError as e:
            return error(404, e.args[0])
        except ValueError as e:
            return error(400, str(e))
        runtime.refresh_cards([card.id])   # reviewed, a person's card wins; back to draft, the collection's may
        for inst in runtime.lab.instruments.values():   # the connected instruments follow at once, not at reconnect
            if inst.card.id == card.id:
                inst.card.status = card.status
        runtime.gate.log.write("card", by="human", card=card.id, status=card.status)
        await asyncio.to_thread(runtime.config_changed, "human (portal)", "card %s marked %s" % (card.id, status),
                                "card")
        return JSONResponse({"id": card.id, "status": card.status})

    async def card_delete(request: Request) -> Response:
        """POST {id}: delete one of the lab's cards. A reviewed one is the owner's to delete (the PIN, and never a
        trainee's): Kelvin's own card of that id, or the collection's, may then apply with wider limits."""
        body = await request.json()
        card_id = str(body.get("id") or "")
        mine = runtime.cards_dir is not None and (runtime.cards_dir / carddraft.file_for(card_id)).exists()
        # an instrument of the lab with this card, and no other card of its id (Kelvin's own, the collection's): it
        # would be left out of the lab from its next start. Said, naming it, and nothing deleted (review of 0.3.45, 6.3)
        users = sorted(n for n, ic in runtime.lab.config.instruments.items() if ic.card == card_id)
        if mine and users and card_id not in kelvin_ids(collection_on()):
            return error(409, "%s %s this card, and Kelvin has no other card %s: deleting it would leave %s out of "
                              "your lab from its next start. Give %s another card first (Lab, Set up…), or take %s out "
                              "of the lab config; then delete the card." % (
                                  and_list(users), "uses" if len(users) == 1 else "use", card_id,
                                  "it" if len(users) == 1 else "them", "it" if len(users) == 1 else "them",
                                  "it" if len(users) == 1 else "them"))
        was = card_before(card_id) if mine else None
        if was is not None and config_widens("cards/" + carddraft.file_for(card_id), was, None):
            refused = needs_owner(body, "Deleting a reviewed card")
            if refused:
                return refused
        try:
            carddraft.delete(runtime.cards_dir, card_id)
        except KeyError as e:
            return error(404, e.args[0])
        await asyncio.to_thread(runtime.config_changed, "human (portal)", "card %s deleted" % card_id, "card")
        # the collection's or Kelvin's own card of that id again (with a person's review of it), if there is one
        runtime.refresh_cards([card_id])
        return JSONResponse({"ok": True, "reconnect": sorted(n for n, i in runtime.lab.instruments.items()
                                                             if i.card.id == card_id)})

    async def card_try(request: Request) -> Response:
        """Try a card on an address a person typed: who it is, and every reading; nothing is set."""
        from .. import cardtry
        body = await request.json()
        card, problems, _ = carddraft.check(str(body.get("yaml") or ""))
        if card is None:
            return error(400, "Fix the card first: " + "; ".join(problems[:3]))
        address = str(body.get("address") or "").strip()
        if not address:
            return error(400, "Give the address to try it on, as in the lab config.")
        try:   # as one change to the lab: never beside a run, nor a second session to a lab instrument
            result = await asyncio.to_thread(runtime.card_try, card, address)
        except LabBusy as e:
            return error(409, str(e))
        except Exception as e:
            return error(400, "Could not try it: %s" % (str(e).splitlines()[0][:300] if str(e) else type(e).__name__))
        runtime.gate.log.write("card_try", by="human", card=card.id, address=address, **cardtry.recorded(result))
        return JSONResponse(dict(result, summary=cardtry.summary(result)))

    offers: Dict[str, Tuple[float, Any]] = {}   # the cards' previews (Send to the collection) open now, by their tickets

    async def card_contribute(request: Request) -> Response:
        """A card the lab reviewed, to Kelvin's public instrument collection (contribute.py). POST {id}: what would go,
        and where, for the person to see first, with a ticket for it: the lab owner's, as is all that leaves the lab
        (the PIN when one is set; never a trainee). POST {ticket, open}: the person went ahead with that preview, as
        they saw it. In the Kelvin window (open) Kelvin opens the form in this computer's browser itself and copies the
        card when it is too long for the link; a browser's page does both itself (open false). Either way the record
        says so. Kelvin submits nothing: the person does, on GitHub, from their own account."""
        body = await request.json()
        now = time.monotonic()
        for ticket in [t for t, (at, _) in offers.items() if now - at > OFFER_S]:
            offers.pop(ticket, None)
        ticket = str(body.get("ticket") or "")
        if ticket:
            held = offers.pop(ticket, None)
            if held is None:
                return error(410, "That preview is no longer open: press Send to the collection again.")
            offer, here = held[1], bool(body.get("open"))
            if here and channel(request)[0] != "portal":   # a phone opens the form in its own browser
                return error(403, "Kelvin opens the form on this computer only for the Kelvin window here.")
            opened, copied = await asyncio.to_thread(contribute.hand_over, offer) if here else (False, False)
            runtime.gate.log.write("card_offered", by=person(request), card=offer.card_id,
                                   instrument=offer.fields.get("instrument") or None,
                                   where="this computer's browser" if here else "the person's browser",
                                   opened=opened if here else None, copied=copied if here and offer.copy else None)
            return JSONResponse({"opened": opened, "copied": copied, "copy": offer.copy, "url": offer.url})
        ref = str(body.get("id") or "")
        try:   # a draft, or a card with nothing new, says so before anyone is asked for the PIN
            await asyncio.to_thread(contribute.reviewed_card, ref, runtime.cards_dir, runtime.lab, runtime.collection)
        except KeyError as e:
            return error(404, e.args[0] if e.args else str(e))
        except ValueError as e:
            return error(409, str(e))
        refused = needs_owner(body, "Sending a card to the public instrument collection")
        if refused:
            return refused
        try:
            offer = await asyncio.to_thread(contribute.gather, runtime, ref)
        except KeyError as e:
            return error(404, e.args[0] if e.args else str(e))
        except ValueError as e:
            return error(409, str(e))
        ticket = secrets.token_urlsafe(18)
        offers[ticket] = (now, offer)
        return JSONResponse({"ticket": ticket, "id": offer.card_id, "question": contribute.question(offer),
                             "items": contribute.preview(offer), "url": offer.url, "copy": offer.copy,
                             "yaml": offer.yaml, "repository": offer.repository})

    async def card_draft(request: Request) -> Response:
        """Draft a card from manual text with a model (the default one unless named); checked, repaired once."""
        body = await request.json()
        manual = str(body.get("manual") or "").strip()
        if len(manual) < 200:
            return error(400, "Paste the manual's command reference or the maker's example scripts (at least a few "
                              "commands or functions with their arguments).")
        key = str(body.get("model") or "")
        if not key:   # the default model (Settings' choice, else Claude Opus)
            key = defaults_of(await agent.models())["default_model"] or ""
        try:
            provider, model_id = agent.provider_for(key)
        except ValueError as e:
            return error(400, str(e))
        try:
            answer = await asyncio.wait_for(review.ask(provider, model_id, carddraft.DRAFT_SYSTEM,
                                                       carddraft.draft_prompt(manual, str(body.get("name") or ""))), 300)
            text = carddraft.extract_yaml(answer)
            card, problems, warnings = carddraft.check(text)
            if problems:   # one round of repair, with the checker's own words
                answer = await asyncio.wait_for(review.ask(provider, model_id, carddraft.DRAFT_SYSTEM,
                                                           carddraft.repair_prompt(text, problems)), 300)
                text = carddraft.extract_yaml(answer)
                card, problems, warnings = carddraft.check(text)
        except asyncio.TimeoutError:
            return error(504, "The model did not finish the card within 5 minutes; try a shorter manual excerpt.")
        except Exception as e:
            return error(502, "The model could not draft it: %s" % agent.failure(key, e))
        notes = answer.split("```")[-1].strip() if answer.count("```") >= 2 else ""
        return JSONResponse({"yaml": text, "id": card.id if card else None, "problems": problems, "warnings": warnings,
                             "notes": notes[:800], "model": key})

    # ------------------------------------------------------------------ phones and remote access

    def phone_view() -> Dict[str, Any]:
        on, port = settings.phone
        live = remote.port
        return {"on": on, "port": port, "listening": live is not None, "error": remote.error,
                "addresses": addresses(live or port), "devices": settings.device_views(),
                "firewall": firewall_state() if live is not None else None}

    async def start_phone() -> None:
        on, port = settings.phone
        if not on:
            await remote.stop()
            return
        try:
            await remote.start(guard, port)
        except OSError as e:
            remote.error = "Could not listen on port %d: %s" % (port, e.strerror or e)
        if remote.port is not None:
            log.info("phone access on: %s", ", ".join("%s (%s)" % (a["url"], a["kind"]) for a in addresses(remote.port))
                     or "port %d" % remote.port)

    async def phone(request: Request) -> Response:
        """GET: phone access and the phones that reach Kelvin directly. POST {on, port}: switch phone access (this
        computer only)."""
        if request.method == "POST":
            body = await request.json()
            try:
                settings.set_phone(bool(body.get("on")), int(body.get("port") or settings.phone[1]))
            except (TypeError, ValueError) as e:
                return error(400, str(e))
            await start_phone()
        return JSONResponse(await asyncio.to_thread(phone_view))

    async def phone_direct(request: Request) -> Response:
        """Only for a phone that came through the Kelvin hub (relay.py): POST gives it its own token for reaching this
        computer directly, on the lab network or through Tailscale, when phone access is on; DELETE forgets it (the
        phone signed out of the Kelvin account)."""
        d = (request.scope.get("kelvin") or {}).get("device") or {}
        if d.get("via") != "hub" or not d.get("id"):
            return error(404, "not found")
        if request.method == "DELETE":
            return JSONResponse({"ok": settings.remove_phone(str(d["id"]))})
        if remote.port is None:
            return JSONResponse({"available": False,
                                 "reason": "Phone access is off on the Kelvin computer, so your phone reaches it "
                                           "through the Kelvin hub."})
        device, token = remote.issue(str(d.get("name") or "Phone"), "control", str(d["id"]))
        found = addresses(remote.port)
        return JSONResponse({"available": True, "token": token, "name": device["name"],
                             "computer": socket.gethostname(), "addresses": [a["url"] for a in found],
                             "routes": [{"url": a["url"], "kind": a["kind"]} for a in found]})

    async def phone_firewall(request: Request) -> Response:
        """Ask Windows to let phones through its firewall (Windows shows its own permission prompt; this computer only)."""
        if remote.port is None:
            return error(400, "Switch on phone access first.")
        ok, said = await asyncio.to_thread(allow_through_firewall, remote.port, sys.executable)
        log.info("phone access, firewall: %s", said)
        if not ok:
            return error(409, said)
        return JSONResponse(await asyncio.to_thread(phone_view))

    async def device(request: Request) -> Response:
        try:
            settings.remove_device(request.path_params["device_id"])
        except KeyError as e:
            return error(404, e.args[0])
        return JSONResponse({"ok": True})

    async def forget_me(request: Request) -> Response:
        """A phone forgets this computer: Kelvin forgets the phone's token too."""
        d = (request.scope.get("kelvin") or {}).get("device")
        if not d:
            return error(404, "this is not a phone")
        settings.remove_device(d["id"])
        return JSONResponse({"ok": True})

    async def me(request: Request) -> Response:
        k = request.scope.get("kelvin") or {}
        d = k.get("device") or {}
        out = {"role": k.get("role") or "owner", "name": d.get("name"), "lab": runtime.lab.config.name}
        if d:   # for the Kelvin phone app: which computer this is, and its other addresses (Tailscale away from the lab)
            found = addresses(remote.port) if remote.port else []
            out.update(computer=socket.gethostname(), version=__version__, api=PHONE_API,
                       addresses=[a["url"] for a in found], routes=[{"url": a["url"], "kind": a["kind"]} for a in found])
        return JSONResponse(out)

    # ------------------------------------------------------------------ reports

    async def reports_view(request: Request) -> Response:
        """GET: recent reports. POST {scope: chat|project|today|last|run, chat_id, project_id, run, last, title,
        summary, format}: write one. Today's runs and the last N are those of the chat it is asked from (chat_id),
        and of its project: never another project's or chat's unshared work (left, the runs it left out)."""
        if request.method == "GET":
            return JSONResponse({"reports": await asyncio.to_thread(runtime.reports_index),
                                 "folder": str(runtime.reports_dir)})
        body = await request.json()
        scope = str(body.get("scope") or "")
        notes: List[Any] = []
        references: List[str] = []
        title = str(body.get("title") or "")
        left = 0
        try:
            if scope in ("chat", "project"):
                chat = store.load(str(body.get("chat_id") or ""))
                chats, project = agent.chats_for_report(chat) if scope == "project" else ([chat], None)
                runs = [r for r in runs_in(chats) if runtime.runs.find(r)]
                notes = agent.report_notes(project)
                references = agent.report_references(project)
                title = title or ("%s report" % project["name"] if project else chat.get("title") or "")
            elif scope in ("today", "last"):
                last = max(1, min(50, int(body.get("last") or 5))) if scope == "last" else 0
                with runtime.viewing(chat_viewer(body.get("chat_id"), person=True)):
                    runs, left = await asyncio.to_thread(runtime.picked, None, "today" if scope == "today" else "",
                                                         last)
            elif scope == "run":
                runs = runtime.pick_runs([str(body.get("run") or "")])
            else:
                return error(400, "scope must be chat, project, today, last or run")
        except KeyError as e:
            return error(404, e.args[0] if e.args else "not found")
        except (TypeError, ValueError) as e:
            return error(400, str(e))
        if not runs:
            return error(400, "There are no runs to report here yet%s." % (
                " (%s: report them from a chat of their project)" % not_shown(left) if left else ""))
        try:
            files = await asyncio.to_thread(runtime.report, runs, title, str(body.get("summary") or ""),
                                            str(body.get("format") or "pdf"), notes, "human", references)
        except ValueError as e:
            return error(400, str(e))
        return JSONResponse({"files": [{k: v for k, v in f.items() if k != "path"} for f in files],
                             "runs": len(runs), "left": left, "folder": str(runtime.reports_dir)})

    async def report_file(request: Request) -> Response:
        try:
            path = await asyncio.to_thread(runtime.report_path, request.path_params["name"])
        except KeyError as e:
            return error(404, e.args[0])
        media = "application/pdf" if path.suffix == ".pdf" else \
            "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        return FileResponse(path, media_type=media, filename=path.name)

    async def run_file(request: Request) -> Response:
        """A run's report or its data (run.h5), to download; a script run's script.py (as it ran), output.txt and
        commands.jsonl as plain text to read, on this computer only (phones get none of it)."""
        name = request.path_params["name"]
        if name in runtime.RUN_SEEN and role_of(request) != "owner":
            return error(403, "A script's own files are read on the Kelvin computer.")
        try:
            path = await asyncio.to_thread(runtime.run_file, request.path_params["run_id"], name)
        except KeyError as e:
            return error(404, e.args[0])
        if path.name in runtime.RUN_SEEN:   # text only, never a page or a program: the browser shows it as it is
            headers = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox"}
            try:
                data, total = await asyncio.to_thread(text_tail, path, TEXT_TAIL)
            except OSError as e:
                return error(500, "Kelvin couldn't read %s: %s" % (path.name, e.strerror or e))
            if len(data) < total:   # its last part only: a script's output can run to many megabytes
                headers["X-Kelvin-Cut"] = str(total)
            return Response(data, media_type="text/plain; charset=utf-8", headers=headers)
        media = {".pdf": "application/pdf", ".h5": "application/x-hdf5",
                 ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation"}[path.suffix]
        return FileResponse(path, media_type=media, filename="%s-%s" % (request.path_params["run_id"], path.name))

    async def run_export(request: Request) -> Response:
        """A run's data to download, written by code (export.py): ?format=csv (data.csv, a zip with the traces' CSVs
        when it has traces), xlsx or npz. The files are kept in the run's folder too."""
        from .. import export
        try:
            folder = await asyncio.to_thread(runtime._run_dir, request.path_params["run_id"])
            data, name, media = await asyncio.to_thread(export.download, folder,
                                                        request.query_params.get("format", "csv"))
        except KeyError as e:
            return error(404, e.args[0] if e.args else "no such run")
        except export.ExportError as e:
            return error(400, str(e))
        except ImportError:
            return error(400, "NumPy isn't installed here, so only CSV and Excel can be written")
        except OSError as e:
            return error(500, "Could not write the export: %s" % e)
        return Response(data, media_type=media, headers={"Content-Disposition": 'attachment; filename="%s"' % name})

    async def run_open(request: Request) -> Response:
        """Open a run's file (or, with no name, its folder) on this computer."""
        run_id, name = request.path_params["run_id"], request.path_params.get("name")
        try:   # a script's own files are read in Kelvin, never opened: Windows could run script.py
            path = await asyncio.to_thread(lambda: runtime.run_file(run_id, name, opening=True) if name
                                           else runtime._run_dir(run_id))
        except KeyError as e:
            return error(404, e.args[0])
        try:
            open_path(path)
        except OSError as e:
            return error(500, "Could not open it: %s" % e)
        return JSONResponse({"ok": True})

    async def report_open(request: Request) -> Response:
        """Open a report in this computer's PDF viewer or PowerPoint (Kelvin runs on the user's own computer)."""
        try:
            path = await asyncio.to_thread(runtime.report_path, request.path_params["name"])
        except KeyError as e:
            return error(404, e.args[0])
        try:
            open_path(path)
        except OSError as e:
            return error(500, "Could not open it: %s" % e)
        return JSONResponse({"ok": True})

    # ------------------------------------------------------------------ watches, alarms, notifications

    async def watches_view(request: Request) -> Response:
        """GET: watches and recent alarms. POST {key, above, below, for_s, note, lab_wide}: a person adds a watch (the
        mounted sample's, ending when it is taken out, unless lab_wide)."""
        if request.method == "POST":
            body = await request.json()

            def num(name: str) -> Any:   # a number, or one with its unit ("10 mV"): add_watch reads it in its unit
                v = body.get(name)
                return None if v in (None, "") else v if isinstance(v, str) else float(v)
            try:   # it writes the watches and the record: never on the portal's own loop (a data folder may stall)
                view = await asyncio.to_thread(lambda: runtime.add_watch(
                    str(body.get("key") or ""), num("above"), num("below"), num("for_s") or 0.0,
                    str(body.get("note") or ""), source="person", lab_wide=bool(body.get("lab_wide"))))
            except KeyError as e:
                return error(404, e.args[0] if e.args else "no such reading")
            except (TypeError, ValueError) as e:
                return error(400, str(e))
            return JSONResponse(view)
        return JSONResponse({"watches": runtime.monitor.list(), "alarms": runtime.alarms_view()})

    async def watch_view(request: Request) -> Response:
        try:
            await asyncio.to_thread(runtime.remove_watch, request.path_params["watch_id"], source="person")
        except KeyError as e:
            return error(404, e.args[0])
        except PermissionError as e:
            return error(403, str(e))
        return JSONResponse({"ok": True})

    async def alarm_ack(request: Request) -> Response:
        """A person's Got it, from the portal or a phone: kept with the alarm and in the record, with who and where.
        {"checked": true}: they say the device was checked after a guard's trip, too (auto_after_trip: checked)."""
        try:
            body = await request.json()
        except Exception:   # a Got it with no body, as phones send it
            body = {}
        checked = bool(body.get("checked")) if isinstance(body, dict) else False
        ok = await own_thread(runtime.acknowledge_alarm, request.path_params["alarm_id"], person(request),
                              *channel(request), checked)   # on a thread of its own: never behind the shared polls
        return JSONResponse({"ok": ok}, status_code=200 if ok else 404)

    def lab_memory_now(said: str = "") -> Dict[str, Any]:
        from .. import labmemory
        notes = labmemory.ordered(runtime.lab_notes(), runtime.lab.instruments)   # as the chats' brief has them
        return {"notes": [labmemory.view(n) for n in notes], "kinds": list(labmemory.KINDS),
                "stamp": runtime.lab_memory_stamp(), "said": said}

    async def lab_memory_view(request: Request) -> Response:
        """GET: the lab's memory for the Lab panel, every note with who wrote it and when (labmemory.py). POST {kind,
        text, instruments}: a person at this computer keeps a note, as theirs (their account), and the lab's record
        says so. Phones can't (remote.py), nor Claude's clicks while it operates the screen (Guard)."""
        if request.method == "POST":
            body = await request.json()
            said, failed = await asyncio.to_thread(runtime.keep_lab_note, body.get("kind"), body.get("text"),
                                                   body.get("instruments"), "", person(request), runtime.user)
            if failed:
                return error(400, said[len("not kept: "):] if said.startswith("not kept: ") else said)
            return JSONResponse(await asyncio.to_thread(lab_memory_now, said.split(":")[0]))
        return JSONResponse(await asyncio.to_thread(lab_memory_now))

    async def lab_memory_note(request: Request) -> Response:
        """POST {kind, text, instruments}: a person changes a note (what it said before stays with it); DELETE: a
        person deletes it. Both go in the lab's record, with who did it."""
        note_id = request.path_params["note_id"]
        try:
            if request.method == "DELETE":
                await asyncio.to_thread(runtime.remove_lab_note, note_id, person(request), runtime.user)
            else:
                body = await request.json()
                fields = {k: body[k] for k in ("kind", "text", "instruments") if k in body}
                await asyncio.to_thread(runtime.change_lab_note, note_id, person(request), runtime.user, **fields)
        except KeyError as e:
            return error(404, e.args[0] if e.args else "no such note")
        except ValueError as e:   # LabMemoryError: what is wrong with the note, in words
            return error(400, str(e))
        return JSONResponse(await asyncio.to_thread(lab_memory_now))

    async def notify_test(request: Request) -> Response:
        return JSONResponse({"result": await asyncio.to_thread(runtime.notifier.test)})

    async def team_view(request: Request) -> Response:
        """GET ?after=<id> (or ?before=<id>, scrolling back): the team chat's messages, oldest first, and the newest's
        id. POST {name, text}: a message under the name its writer chose; the account signed in and where it came
        from go with it (teamchat.py). Everyone here reads the same chat, as the lab's memory."""
        if request.method == "POST":
            body = await request.json()
            if not isinstance(body, dict):
                return error(400, "send {name, text}")
            user = session["user"]
            account = str(user.get("display") or user.get("name") or "") if user else ""
            where, phone = channel(request)
            try:
                m = await asyncio.to_thread(team.post, body.get("name"), body.get("text"), account,
                                            "phone %s" % phone if where == "phone" else "portal")
            except TeamChatError as e:
                return error(400, str(e))
            return JSONResponse({"message": m, "last": m["id"]})
        q = request.query_params
        try:
            after, before, limit = int(q.get("after") or 0), int(q.get("before") or 0), int(q.get("limit") or 200)
        except ValueError:
            return error(400, "after, before and limit are numbers")
        messages = team.before(before, limit) if before else team.since(after, limit)
        return JSONResponse({"messages": messages, "last": team.last})

    async def sample_pictures(request: Request) -> Response:
        """GET ?device=<id>&name=<name>: a sample's pictures, newest first. POST the picture's bytes (X-File-Name: its
        name, URL-encoded; ?device, ?name and ?caption): kept with the sample, as given (samples.py)."""
        from urllib.parse import unquote
        q = request.query_params
        device, name = str(q.get("device") or "") or None, str(q.get("name") or "")
        if request.method == "POST":
            data = await request.body()
            file = unquote(request.headers.get("X-File-Name", ""))
            ext = file.rsplit(".", 1)[-1] if "." in file else ""
            said = await asyncio.to_thread(runtime.add_sample_picture, name, data, ext, str(q.get("caption") or ""),
                                           "added in Project settings as %s" % (file or "a picture"), device)
            if not said.startswith("kept"):
                return error(400, said)
        pictures = await asyncio.to_thread(runtime.sample_pictures, name, 0, device)
        return JSONResponse({"pictures": [{k: p.get(k) for k in ("file", "caption", "at", "by", "account", "shown",
                                                                    "bytes")} for p in pictures]})

    async def sample_picture(request: Request) -> Response:
        """GET ?device=<id>&name=<name>&file=<file>: one of a sample's pictures."""
        from ..samples import PICTURES, SampleBook
        q = request.query_params
        try:
            path, _ = SampleBook(runtime.data_dir).picture(str(q.get("device") or "") or None, str(q.get("name") or ""),
                                                           str(q.get("file") or ""))
            data = path.read_bytes()
        except (KeyError, OSError) as e:
            return error(404, str(e.args[0] if e.args else e))
        return Response(data, media_type=PICTURES.get(path.suffix.lstrip(".").lower(), "application/octet-stream"),
                        headers={"Cache-Control": "private, max-age=31536000, immutable"})   # never changed

    async def notebook_view(request: Request) -> Response:
        """GET ?day=YYYY-MM-DD&chat=<id>: the Analysis pane's Notebook, as the person in that chat sees the lab (no
        chat named: everything): the days that have entries or a record (newest first), the day's entries (latest
        version, status, number check, signatures), the reports made that day that are still in the reports folder
        (their names there) and the day's record in lines. POST {title, body, aim, day, entry}: a person's entry,
        or their new version of one."""
        from datetime import datetime
        from .. import notebook as nb
        from ..agent.runtime import event_line
        if request.method == "POST":
            body = await request.json()
            if not isinstance(body, dict):
                return error(400, "send {title, body}")
            said = await asyncio.to_thread(runtime.write_entry, str(body.get("title") or ""), str(body.get("body") or ""),
                                           str(body.get("aim") or ""), None, None, "", str(body.get("day") or ""),
                                           str(body.get("entry") or ""), "human")
            if said.startswith("not kept"):
                return error(400, said)
            return JSONResponse({"said": said})
        day = str(request.query_params.get("day") or "")[:10] or datetime.now().date().isoformat()
        seen = chat_viewer(request.query_params.get("chat"), person=True) if "chat" in request.query_params else None

        def look() -> Dict[str, Any]:
            entries = {k: e for k, e in nb.read(runtime.data_dir).items()   # never another project's unshared work
                       if runtime.may_see(nb.marks(e))}
            events = runtime.seen_events(runtime.gate.log.events())
            from ..eln import DAY_TYPES, _day_log
            from ..reports.collect import refused_command
            days = sorted({str(nb.latest(e).get("day")) for e in entries.values()} |
                          {str(e.get("wall", ""))[:10] for e in events if e.get("type") in DAY_TYPES
                           or refused_command(e)}, reverse=True)
            # who wrote it, by the one rule the notebook tool and every record name it by (notebook.written_by): the
            # page once said "Kelvin", "Drafted by Kelvin with an agent over MCP", of "Kelvin's AI for Mei Chen"'s
            today = [{"id": k, "status": nb.status(e), "signs": e["signs"], "versions": len(e["versions"]),
                      "written_by": nb.written_by(nb.latest(e)),
                      **{x: nb.latest(e).get(x) for x in ("title", "aim", "body", "day", "by", "account", "ai", "check",
                                                          "runs", "samples", "amends", "at", "version")}}
                     for k, e in entries.items() if nb.latest(e).get("day") == day]
            on_day = [e for e in events if str(e.get("wall", "")).startswith(day)]
            record = _day_log(on_day, day, event_line)   # as the day's ELN record has it: a refused change too
            reports: List[str] = []   # the reports made that day, still in the reports folder: Open, Download
            for e in on_day:
                name = str(e.get("name") or "") if e.get("type") == "report" else ""
                if name and name not in reports and ".." not in Path(name).parts \
                        and (runtime.reports_dir / name).is_file():
                    reports.append(name)
            return {"day": day, "days": [d for d in days if d][:60], "entries": today, "reports": reports,
                    "record": record, "me": runtime.user}
        with runtime.viewing(seen):
            return JSONResponse(await asyncio.to_thread(look))

    async def notebook_sign(request: Request) -> Response:
        """POST {entry, role, version}: the person signed in signs an entry (author) or witnesses it (another
        person): the version the page showed them, never one written since (notebook.sign)."""
        body = await request.json()
        if not isinstance(body, dict) or not str(body.get("entry") or "").strip():
            return error(400, "send {entry, role, version}")
        if not runtime.user:
            return error(400, "Sign in to Kelvin to sign entries: a signature names the person.")
        version = body.get("version")
        if version is not None and not (isinstance(version, int) and not isinstance(version, bool)):
            return error(400, "version is the number of the version shown")
        try:
            sig = await asyncio.to_thread(runtime.sign_entry, str(body["entry"]).strip(),
                                          "witness" if body.get("role") == "witness" else "author", version)
        except ValueError as e:
            return error(400, str(e))
        return JSONResponse({"signed": sig})

    async def notebook_draft(request: Request) -> Response:
        """POST {day, model}: the Notebook's subagent drafts the day's entry (web/notebook.py), streamed as
        NDJSON: each lookup, then done {entry, said}."""
        try:
            body = await request.json()
        except ValueError:
            body = None
        from datetime import datetime
        body = body if isinstance(body, dict) else {}
        day = str(body.get("day") or "")[:10] or datetime.now().date().isoformat()
        return stream_events(lambda emit: agent.draft_entry(day, str(body.get("model") or ""), emit))

    async def analysis_view(request: Request) -> Response:
        """POST {spec}: the Analysis panel's spec worked out (workbench.py): each curve after its steps, and its fit.
        It reads runs and changes nothing."""
        body = await request.json()
        spec = body.get("spec") if isinstance(body, dict) else None
        try:
            return JSONResponse(await workbench.off_thread(workbench.compute, runtime, spec or {}))
        except workbench.AnalysisError as e:
            return error(400, str(e))
        except Exception as e:   # said in words, never a bare 500
            log.exception("analysis failed")
            return error(500, "the analysis failed: %s" % (str(e) or e.__class__.__name__))

    async def analysis_columns(request: Request) -> Response:
        """GET ?run=<id>: what a run offers the Analysis panel: its axes, readings and traces with their units."""
        asked = request.query_params.getlist("run")
        if len(asked) > 1:
            return error(400, "one run at a time")
        try:
            return JSONResponse(await workbench.off_thread(workbench.columns, runtime, (asked or ["last"])[0] or "last"))
        except workbench.AnalysisError as e:
            return error(404, str(e))
        except Exception as e:
            log.exception("analysis columns failed")
            return error(500, "the run can't be read: %s" % (str(e) or e.__class__.__name__))

    async def analysis_csv(request: Request) -> Response:
        """POST {spec}: the Analysis panel's curves as CSV, every point, written by Kelvin's code (workbench.table)."""
        body = await request.json()
        spec = body.get("spec") if isinstance(body, dict) else None
        try:
            name, text = await workbench.off_thread(workbench.table, runtime, spec or {})
        except workbench.AnalysisError as e:
            return error(400, str(e))
        except Exception as e:
            log.exception("analysis CSV failed")
            return error(500, "the analysis failed: %s" % (str(e) or e.__class__.__name__))
        from urllib.parse import quote
        plain = re.sub(r"[^A-Za-z0-9._-]+", "_", name)   # headers are Latin-1: the run's own name goes in filename*
        return Response(text, media_type="text/csv; charset=utf-8", headers={
            "Content-Disposition": "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (plain, quote(name))})

    async def analysis_keep(request: Request) -> Response:
        """POST {spec, curve, name}: a person keeps one curve's fit with its run (run.h5: /fits/<name>), as theirs; the
        lab's record says so."""
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("spec"), dict):
            return error(400, "send {spec, curve, name}")
        try:
            said = await workbench.off_thread(workbench.keep, runtime, body["spec"], body.get("curve") or 0,
                                              str(body.get("name") or ""), person(request), runtime.user,
                                              bool(body.get("replace")))
        except workbench.KeptAlready as e:   # the pane asks the person before it replaces a kept fit
            return JSONResponse({"error": str(e), "exists": e.name}, status_code=409)
        except workbench.AnalysisError as e:
            return error(400, str(e))
        except Exception as e:   # run.h5 held by another program, the run removed meanwhile...
            log.exception("keeping a fit failed")
            return error(500, "not kept: %s" % (str(e) or e.__class__.__name__))
        return JSONResponse({"ok": True, "said": said})

    # ------------------------------------------------------------------ the lab Kelvin controls (people only)

    def busy_problem(setup_too: bool = False) -> Optional[str]:
        """What keeps a person's change to the lab's set-up (Save and connect, Scan, Set up, moving the data folder,
        reading the lab's programs) from going ahead now, said at once: Kelvin answering, a run, or the queue (Save
        and connect once switched the lab under a running queue, and a Scan swept the GPIB board it used).
        setup_too: the instrument set-up at work too, for what would scan or switch the lab under it (Save and
        connect, Scan, reading the lab's programs, which asks who answers at each address); people still sign in."""
        if agent.answering():
            return "Kelvin is answering; wait for it or press stop first."
        live = runtime.live
        if live and live.get("status") == "running":
            return "A plan is running; wait for it to finish or stop it first."
        if runtime.queue.state in ("running", "pausing"):
            return "The queue is running; pause it or stop it first."
        if setup_too and runtime.setting_up:
            said = str((runtime.setup_status or {}).get("message") or "").rstrip(".")
            return "Kelvin is setting up the instruments%s; wait for it to finish." % (" (%s)" % said if said else "")
        return None

    async def lab_view(request: Request) -> Response:
        """GET: which lab Kelvin controls, the user's lab config and the instrument cards.
        POST {yaml, why}: check, save and connect the user's lab. POST {use: "mine"}: connect lab.yaml again."""
        if request.method == "GET":
            await asyncio.to_thread(runtime.config_noticed)   # an edit made by hand is kept as its own change first
            cards = [{"id": c.id, "model": c.model, "kind": c.kind, "vendor": c.vendor, "status": c.status,
                      "identifies": bool(c.idn_pattern)}
                     for c in sorted(runtime.lab.registry, key=lambda c: (c.kind, c.id))]
            return JSONResponse({"name": runtime.lab.config.name, "info": runtime.lab_info, "cards": cards,
                                 "yaml": lab_file.read_text(encoding="utf-8") if lab_file.exists() else "",
                                 "unreviewed": runtime.lab.config.unreviewed(), "setup": setup.status,
                                 "folders": instrument_folders()})
        return await lab_post(await request.json())

    async def lab_post(body: Dict[str, Any], by: str = "human (portal)", why: str = "",
                       rollback: Optional[int] = None) -> Response:
        """A lab config saved and connected (POST /api/lab), or put back from its history (governance.py: a
        rollback is a change like any other). Each change to the file is kept in the lab's config history with who
        and why (configversions.py)."""
        why = why or " ".join(str(body.get("why") or "").split())[:300]
        made: List[Dict[str, Any]] = []
        problem = busy_problem(setup_too=True)
        if problem:
            return error(409, problem)
        use = body.get("use")
        if use != "mine":   # a new lab config, or limits marked reviewed: the owner's, when set
            refused = needs_owner(body)
            if refused:
                return refused
        if body.get("reviewed"):   # a person reviewed the limits of the instruments Kelvin added
            if not lab_file.exists():
                return error(400, "There is no lab config to review.")
            text = mark_reviewed(lab_file.read_text(encoding="utf-8"))
            if runtime.lab_info.get("kind") == "file":
                try:
                    cfg = load_lab_config(text, lab_registry(lab_file.parent))
                except ConfigError as e:
                    return error(400, "The lab config has problems: " + "; ".join(e.errors[:6]))
                if same_setup(cfg, runtime.lab.config):   # only Kelvin's marks go: nothing to connect again
                    tmp = lab_file.with_suffix(".tmp")
                    tmp.write_text(text, encoding="utf-8")
                    tmp.replace(lab_file)
                    made = await asyncio.to_thread(runtime.config_changed, by, why, "reviewed")
                    await asyncio.to_thread(runtime.mark_reviewed, "human (portal)")
                    return JSONResponse({"ok": True, "name": runtime.lab.config.name, "info": runtime.lab_info,
                                         "health": [], "unreviewed": [], "versions": [v["n"] for v in made]})
            body, use, by = {"yaml": text}, None, "human (portal, reviewed)"
        kept: List[str] = []   # instruments added to the file while the person's editor was open, kept in their edit
        seen: Optional[str] = None   # the file as this save found it: it is written only if still so
        try:
            text = str(body.get("yaml") or "") if use != "mine" else (
                lab_file.read_text(encoding="utf-8") if lab_file.exists() else "")
            if not text.strip():
                return error(400, "There is no lab config yet; scan for instruments or write one first.")
            base = body.get("base")   # the file as the person's editor read it: their edit is of that
            if use != "mine" and isinstance(base, str):
                now = await asyncio.to_thread(lambda: lab_file.read_text(encoding="utf-8") if lab_file.exists()
                                              else "")
                seen = now
                if now != base:   # changed since (Kelvin added an instrument from a chat; another window saved)
                    merged, kept = merge_added(text, base, now)
                    if merged is None:   # never saved over: a field report's QICK board left the lab so
                        return JSONResponse({"error": "The lab config changed since you opened it (%s), so your edit "
                                             "was not saved. The editor shows it as it is now; make your edit again, "
                                             "then Save and connect." % config_change_words(base, now),
                                             "yaml": now, "changed": True}, status_code=409)
                    text = merged
            registry = lab_registry(lab_file.parent, runtime.collection)   # Kelvin's, the collection's, the user's
            load_lab_config(text, registry)   # check it before touching any instrument
            # opened before connecting: the switch closes the old lab's instruments first and keeps the ones
            # that are unchanged (runtime.switch_lab), as a camera or a maker's SDK takes one connection
            lab = await asyncio.to_thread(build_lab, text, None, 0, registry, settings.switched_off, True, True)
            envelope, info = None, {"kind": "file", "path": str(lab_file), "error": None, "has_file": True}
            if use != "mine":
                if seen is not None:   # connecting took a while: one more change meanwhile is never saved over
                    again = await asyncio.to_thread(lambda: lab_file.read_text(encoding="utf-8")
                                                    if lab_file.exists() else "")
                    if again != seen:
                        await asyncio.to_thread(lab.close)
                        return JSONResponse({"error": "The lab config changed while Kelvin connected your edit (%s), "
                                             "so it was not saved. The editor shows it as it is now; make your edit "
                                             "again, then Save and connect." % config_change_words(seen, again),
                                             "yaml": again, "changed": True}, status_code=409)
                tmp = lab_file.with_suffix(".tmp")
                tmp.write_text(text, encoding="utf-8")
                tmp.replace(lab_file)
                made = await asyncio.to_thread(runtime.config_changed, by, why, "rollback" if rollback else
                                               "reviewed" if by.endswith("reviewed)") else "config", rollback)
        except ConfigError as e:
            return error(400, "The lab config has problems: " + "; ".join(e.errors[:6]))
        except (AdapterError, OSError, ValueError) as e:
            from .. import envs
            return JSONResponse({"error": envs.for_people(str(e).splitlines()[0]) if str(e) else type(e).__name__,
                                 "install": envs.needed(str(e))}, status_code=400)
        try:
            health = await asyncio.to_thread(runtime.switch_lab, lab, envelope, info, by)
        except RuntimeError as e:
            await asyncio.to_thread(lab.close)   # its connections closed off the portal's loop (a driver may hang)
            return error(409, str(e))
        if auto_setup:   # give new instruments their folders, settings and manuals
            setup.start("lab changed")
        return JSONResponse({"ok": True, "name": lab.config.name, "info": runtime.lab_info, "health": health,
                             "unreviewed": lab.config.unreviewed(), "versions": [v["n"] for v in made],
                             "kept": kept, "yaml": text})

    async def lab_install(request: Request) -> Response:
        """POST {env, packages}: install the makers' packages the lab's instruments need, from the Install button
        shown where the lab can't connect because one is missing: the person's click is their yes (envs.py); then the
        Lab panel connects again."""
        body = await request.json()
        packages = body.get("packages")
        if not isinstance(packages, list) or not packages or not all(isinstance(p, str) for p in packages):
            return error(400, "Say which packages to install.")
        problem = busy_problem()
        if problem:
            return error(409, problem)
        said = await asyncio.to_thread(runtime.install_for_instrument, str(body.get("env") or ""), packages,
                                       why="your lab's instruments", by="human (portal)")
        return JSONResponse({"ok": said.startswith("installed"), "message": said})

    def environment_rows() -> List[Dict[str, Any]]:
        from .. import envs
        rows = []
        for rec in envs.listing(home):
            folder, size = envs.env_dir(rec["name"], home), 0
            for root, _, files in os.walk(folder):
                for f in files:
                    try:
                        size += os.path.getsize(os.path.join(root, f))
                    except OSError:
                        pass
            rows.append({"name": rec["name"], "python": rec.get("python"), "bits": rec.get("bits", 64),
                         "packages": rec.get("packages") or {}, "files": rec.get("files") or [],
                         "for": rec.get("for") or [], "mb": round(size / 1e6, 1), "folder": str(folder)})
        return rows

    async def environments_view(request: Request) -> Response:
        """GET: what Kelvin installed for instruments, each in its environment (envs.py). POST {remove: name}: a
        person removes one in Settings; instruments that use it stop connecting until it is installed again."""
        from .. import envs
        if request.method == "GET":
            return JSONResponse({"environments": await asyncio.to_thread(environment_rows)})
        body = await request.json()
        name = str(body.get("remove") or "")
        problem = busy_problem()
        if problem:
            return error(409, problem)
        try:
            rec = envs.info(name, home)
        except ValueError as e:
            return error(400, str(e))
        if rec is None:
            return error(404, "There is no environment %s." % name)
        whole = await asyncio.to_thread(envs.remove, name, home)
        runtime.gate.log.write("environment_removed", by="human (portal)", env=name)
        return JSONResponse({"ok": True, "message": "Removed %s%s." % (
            name, "" if whole else "; some of its files are in use, and go when Kelvin next starts")})

    def instrument_folders() -> List[Dict[str, Any]]:
        out = []
        for name, inst in runtime.lab.instruments.items():
            if inst.simulated:
                continue
            p = profiles.info(home, name)
            m = p.get("manual") or {}
            out.append({"name": name, "model": inst.card.model, "folder": p["folder"], "identity": p.get("identity"),
                        "parsed": p.get("parsed") or {}, "address": inst.config.address,
                        "answered_with": p.get("answered_with"), "manual": p.get("has_manual"),
                        "manual_pages": m.get("pages"), "manual_file": m.get("file"), "manual_from": m.get("url"),
                        "manual_title": inst.card.manual, "manual_url": inst.card.manual_url,
                        "settings_at": p.get("settings_read_at"),
                        "calibration": profiles.calibration_view(home, name)})   # Calibration… on its row
        return out

    def real_instrument(name: str) -> Any:
        inst = runtime.lab.instruments.get(name)
        if inst is None or inst.simulated:
            raise KeyError("no instrument %r on this computer" % name)
        return inst

    async def setup_view(request: Request) -> Response:
        """GET: where setting up the connected instruments is. POST: a person asks Kelvin to set them up again."""
        if request.method == "POST":
            problem = busy_problem()   # one already at work: its status, as it goes on
            if problem:
                return error(409, problem)
            setup.start("asked")
        return JSONResponse(dict(setup.status, folders=instrument_folders()))

    async def instrument_manual(request: Request) -> Response:
        """POST: fetch the manual from the maker ({force: true} fetches it again). PUT with a PDF body: use this one."""
        name = request.path_params["name"]
        try:
            inst = real_instrument(name)
        except KeyError as e:
            return error(404, e.args[0])
        try:
            if request.method == "PUT":
                data = await request.body()
                if data[:5] != b"%PDF-":
                    return error(400, "That is not a PDF.")
                if len(data) > profiles.MAX_MANUAL:
                    return error(400, "The PDF is too large.")
                manual = await asyncio.to_thread(profiles.save_manual, home, name, inst.card, data)
            else:
                raw = await request.body()
                force = bool(json.loads(raw).get("force")) if raw.strip() else False
                manual = await asyncio.to_thread(profiles.fetch_manual, home, name, inst.card, profiles.http_get, force)
        except (LookupError, ValueError, OSError, RuntimeError) as e:
            return error(400, str(e).splitlines()[0] if str(e) else type(e).__name__)
        return JSONResponse({"ok": True, "manual": manual, "folders": instrument_folders()})

    async def folder_view(request: Request) -> Response:
        """A chat's folder, where its runs go. GET ?project=: where a new chat (in that project) starts, the data
        folder's runs, and the folders this person chose lately. POST {path, project}: a folder the person picked
        for a new chat, checked and kept (the chat is made at its first message); path null: the data folder.
        POST {open: true, chat or project}: show it on this computer."""
        if request.method == "GET":
            return JSONResponse({"folder": suggested_folder(request.query_params.get("project") or None),
                                 "data": str(runtime.data_dir / "runs"), "recent": settings.recent_folders})
        body = await request.json()
        project = body.get("project") or None
        try:
            if body.get("open"):
                chat_id = str(body.get("chat") or "")
                where = Path((store.load(chat_id).get("folder") if chat_id else suggested_folder(project))
                             or runtime.data_dir / "runs")
                if where == runtime.data_dir / "runs":
                    where.mkdir(parents=True, exist_ok=True)   # before the first run
                open_path(where)
                return JSONResponse({"ok": True})
            if not str(body.get("path") or "").strip():   # new chats start in the data folder again
                keep_folder(None, project)
                return JSONResponse({"folder": str(runtime.data_dir / "runs")})
            path = await asyncio.to_thread(chat_folder, body.get("path"))
            keep_folder(path, project)
        except KeyError as e:
            return error(404, e.args[0])
        except ValueError as e:
            return error(400, str(e))
        except OSError as e:
            return error(500, "Could not open it: %s" % (e.strerror or e))
        return JSONResponse({"folder": path})

    # the folder browser's readings, each on a thread of its own that never holds up Kelvin's exit: a network folder
    # that is away (the OS gives up on it after 20-40 s) keeps only that thread, never one of the server's shared ones,
    # which the lab's state and a Stop's work wait for; the same path asked again meanwhile waits for the same reading
    reading: Dict[str, "asyncio.Future[Any]"] = {}

    def read_folder(asked: str) -> "asyncio.Future[Any]":
        """browse.listing(asked) on a thread of its own, or the reading of it under way: its listing, or its error."""
        loop = asyncio.get_running_loop()
        if asked in reading and reading[asked].get_loop() is loop:   # (a server started again has a loop of its own)
            return reading[asked]
        done = reading[asked] = loop.create_future()

        def settle(listed: Any, problem: Optional[BaseException]) -> None:
            if reading.get(asked) is done:
                del reading[asked]
            if done.cancelled():
                return
            if problem is None:
                done.set_result(listed)
            else:
                done.set_exception(problem)
                done.exception()   # taken, so a reading nobody waits for any more is never logged as unhandled

        def work() -> None:
            try:
                listed, problem = browse.listing(asked), None
            except BaseException as e:   # said to the request, as asyncio.to_thread says it
                listed, problem = None, e
            try:
                loop.call_soon_threadsafe(settle, listed, problem)
            except RuntimeError:   # the server stopped meanwhile
                pass
        threading.Thread(target=work, name="kelvin-browse", daemon=True).start()
        return done

    async def browse_view(request: Request) -> Response:
        """GET ?path=: the folders in a folder, for choosing one in a browser on this computer (browse.py, the page's
        folder browser): their names, never a file's contents, within browse.WAIT seconds (504 after). This computer's
        own browser only: a phone is refused whatever its role (an owner's passes the roles' rules, so its being a
        phone is what counts)."""
        if (request.scope.get("kelvin") or {}).get("device") is not None:
            return error(403, "Only a browser on the Kelvin computer can look through its folders.")
        asked = request.query_params.get("path") or ""
        try:
            return JSONResponse(await asyncio.wait_for(asyncio.shield(read_folder(asked)), browse.WAIT))
        except asyncio.TimeoutError:
            return error(504, browse.slow(asked))
        except ValueError as e:
            return error(400, str(e))

    async def data_folder(request: Request) -> Response:
        """GET: where runs, the lab record and reports are kept. POST {path, move}: keep them somewhere else.
        POST {open: true}: show the folder on this computer."""
        if request.method == "POST":
            body = await request.json()
            if body.get("open"):
                try:
                    open_path(runtime.data_dir)
                except OSError as e:
                    return error(500, "Could not open it: %s" % e)
                return JSONResponse({"ok": True})
            problem = busy_problem()
            if problem:
                return error(409, problem)
            try:
                result = await asyncio.to_thread(runtime.set_data_dir, str(body.get("path") or "").strip(),
                                                 bool(body.get("move")), "human (portal)")
            except (ValueError, RuntimeError, OSError) as e:
                return error(400, str(e))
            settings.set_data_dir(result["path"])
            return JSONResponse(dict(result, default=str(user_default_data()), problem=None))
        return JSONResponse(dict(await asyncio.to_thread(runtime.data_summary), default=str(user_default_data()),
                                 problem=getattr(runtime, "data_problem", None)))

    async def backup_view(request: Request) -> Response:
        """POST {folder}: the person backs up the records into a folder they chose (backup.py): {said}.
        Only a person does, from this computer's own browser: no chat's tool can, nor choose the folder (audit
        0.3.52, R12); a phone doesn't name folders on this computer."""
        if (request.scope.get("kelvin") or {}).get("device") is not None:
            return error(403, "Back up from a browser on the Kelvin computer.")
        body = await request.json()
        folder = str((body or {}).get("folder") or "").strip() if isinstance(body, dict) else ""
        said = await asyncio.to_thread(runtime.backup_records, folder, who(request))
        if said.startswith("not backed up"):
            return error(400, said)
        return JSONResponse({"said": said})

    def shell_folder() -> str:
        """Where a new shell starts: the lab's first scripts folder, else the person's home folder."""
        for folder in runtime.scripts_folders()[:1]:
            path = Path(folder).expanduser()
            if path.is_dir():
                return str(path)
        return str(Path.home())

    async def shell_socket(ws: WebSocket) -> None:
        """A shell in a Terminal tab (shells.py): the signed-in person's own, on this computer, past the safety gate as
        in any terminal there. Only Kelvin's own page on this computer opens one (socket_refused, here again whatever
        the middleware let through): never a phone, nor the AI, which no tool brings here. The page sends {t: "in", d}
        (keys and pastes), {t: "ack", n} (output its terminal has written), {t: "size", cols, rows} and {t: "close"};
        it gets {t: "hello", kind, program, folder, note}, {t: "out", d}, {t: "note", d}, {t: "lock", on} (while Claude
        works the screen) and, once the shell ended, {t: "exit", code, why}; or {t: "refused", message} when no shell
        can open now. The shell ends when the socket does, whenever that is (as it opened too): its tab closed, the page
        went away, or Kelvin quit."""
        why = socket_refused(ws.scope, settings.access_key, hosts, remote.port, signed_in_now) or (
            None if channel(ws)[0] == "portal" else "The Terminal works only on the Kelvin computer's own screen.")
        if why:
            await ws.close(code=1008, reason=why)   # before it opens: the handshake fails
            return
        # who asks, and their turn: a sign-out or another person's sign-in meanwhile refuses it (shells.open)
        owner, turn = runtime.user, shells.turn

        def still() -> bool:
            return (signed_in_now is None or signed_in_now()) and runtime.user == owner
        await ws.accept(subprotocol=SHELL_PROTOCOL)

        def size(cols: Any, rows: Any) -> Tuple[int, int]:
            try:
                return max(20, min(500, int(cols))), max(5, min(300, int(rows)))
            except (TypeError, ValueError):
                return 80, 24
        try:
            if runtime.operating:
                raise ShellRefused(OPERATING)
            refused = runtime.terminal_refusal()   # the lab's roles: not a trainee's, unless the lab config says so
            if refused:
                raise ShellRefused(refused)
            folder = await asyncio.to_thread(shell_folder)
            shell = await asyncio.to_thread(shells.open, owner, person(ws), folder,
                                            *size(ws.query_params.get("cols"), ws.query_params.get("rows")),
                                            turn=turn, still=still)
        except (ShellRefused, OSError) as e:
            said = str(e) if isinstance(e, ShellRefused) else "Kelvin couldn't start a shell: %s" % (e.strerror or e)
            try:
                await ws.send_json({"t": "refused", "message": said})
                await ws.close(code=1008, reason=said[:120])
            except Exception:   # the page went meanwhile
                pass
            return
        ended = "its connection ended"   # why the shell closes, for the record
        tasks: List[asyncio.Task] = []
        try:   # from here on, a page gone at any moment (a reload as the shell starts) ends its shell
            loop = asyncio.get_running_loop()
            woken, room = asyncio.Event(), asyncio.Event()
            unacked = [0]   # output sent that the page's terminal hasn't written yet (UTF-16 units, as it counts)
            shell.listen(lambda: loop.call_soon_threadsafe(woken.set))
            await ws.send_json({"t": "hello", "id": shell.id, "kind": shell.kind, "program": shell.program,
                                "folder": shell.folder, "note": shell.note,
                                "conpty": os.name == "nt" and shell.kind == "pty"})   # xterm.js wraps as ConPTY does

            async def output() -> None:
                """Its output as it comes, SHELL_WINDOW of it at most on its way to the page at once (a page that
                stalls holds no more of it here; the shell keeps the latest, shells.MAX_PENDING), then its end."""
                try:
                    while True:
                        await woken.wait()
                        woken.clear()
                        while unacked[0] >= SHELL_WINDOW and not shell.ended.is_set():
                            room.clear()
                            try:
                                await asyncio.wait_for(room.wait(), 1.0)
                            except asyncio.TimeoutError:
                                pass
                        done = shell.ended.is_set()
                        text = shell.take()
                        if shell.repaint_due():   # some was left out: its screen drawn again after the gap
                            await asyncio.to_thread(shell.repaint)
                        if text:
                            unacked[0] += len(text.encode("utf-16-le")) // 2
                            await ws.send_json({"t": "out", "d": text})
                        if done:
                            await ws.send_json({"t": "exit", "code": shell.exit_code, "why": shell.why})
                            return
                except Exception:
                    return

            async def lock() -> None:
                """While Claude works the screen, the tab covers its shell and takes no typing or closing: Claude
                neither sees a person's shell in its screenshots nor ends it."""
                locked = False
                try:
                    while not shell.ended.is_set():
                        if bool(runtime.operating) != locked:
                            locked = not locked
                            await ws.send_json({"t": "lock", "on": locked})
                        await asyncio.sleep(LOCK_POLL_S)
                except Exception:
                    return
            tasks += [asyncio.ensure_future(output()), asyncio.ensure_future(lock())]
            said_locked = False
            while True:
                message = await ws.receive()
                if message["type"] == "websocket.disconnect":   # 1001: the page went; 1012: uvicorn stops (Kelvin)
                    code = message.get("code")
                    ended = ("the page closed or reloaded" if code == 1001 else "Kelvin quit" if code == 1012
                             else ended)
                    break
                try:
                    data = json.loads(message.get("text") or "")
                except ValueError:
                    continue
                kind = data.get("t") if isinstance(data, dict) else None
                if kind == "in":
                    if runtime.operating:   # Claude is working the screen: it never types here
                        if not said_locked:
                            await ws.send_json({"t": "note", "d": "Claude is operating this computer, so the "
                                                "Terminal's shells take no typing until it finishes. Press Stop to end "
                                                "it."})
                        said_locked = True
                        continue
                    said_locked = False
                    shell.write(str(data.get("d") or "")[:SHELL_INPUT], raw=data.get("b") is True)
                elif kind == "ack":
                    try:
                        unacked[0] = max(0, unacked[0] - int(data.get("n") or 0))
                    except (TypeError, ValueError):
                        pass
                    room.set()
                elif kind == "size":
                    await asyncio.to_thread(shell.resize, *size(data.get("cols"), data.get("rows")))
                elif kind == "close" and not runtime.operating:   # never Claude's to close
                    ended = "its tab was closed"
                    break
        except Exception:   # the page went away mid-message, or as the shell started
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.shield(asyncio.to_thread(shells.close, shell, ended))

    async def vendor(request: Request) -> Response:
        """xterm.js and its fit addon, as released (VENDOR), for the Terminal's shells: from this computer."""
        name = request.path_params["name"]
        if name not in VENDOR_FILES or not (VENDOR / name).exists():
            return error(404, "not found")
        return FileResponse(VENDOR / name, headers={"Cache-Control": "no-cache"})

    async def instrument_switch(request: Request) -> Response:
        """POST {on}: a person switches an instrument on or off for this lab. Off, Kelvin sends it nothing at all:
        no command, no reading, no health check, no going safe, until a person switches it on again."""
        name = request.path_params["name"]
        body = await request.json()
        on = body.get("on") is True
        if not on and body.get("confirm") is not True and name in runtime.lab.instruments and \
                name not in runtime.lab.switched_off:
            # asked first (the owner's decision, 2026-12-23): it disconnects Kelvin, not the instrument's power, and a
            # lab watch whose action needs it can't act meanwhile (one click took the laser from a watch: Jordan)
            return JSONResponse({"error": runtime.switch_off_said(name), "confirm": True}, status_code=409)
        try:
            await asyncio.to_thread(runtime.switch_instrument, name, on, "human (portal)")
        except KeyError as e:
            return error(404, e.args[0])
        except RuntimeError as e:
            if isinstance(e, AdapterError):
                from .. import envs
                return error(400, "%s could not be connected: %s" % (name, envs.for_people(str(e).splitlines()[0])))
            return error(409, str(e))
        except (OSError, ValueError) as e:
            return error(400, "%s could not be connected: %s" % (name, str(e).splitlines()[0] if str(e) else e))
        settings.set_switched_off(runtime.lab.config.name, runtime.lab.switched_off)
        return JSONResponse({"ok": True, "instruments": runtime.instruments()})

    async def instrument_rename(request: Request) -> Response:
        """POST {to}: a person renames one of the lab's instruments (Lab panel), as two of one model are told apart
        (lockin_Vxx, lockin_Vxy). Its entry, and every instrument.parameter of it, in the lab config (comments kept:
        discovery.rename_in_config), kept as a version in its history; the lab opens again with it, its connection
        moving over unclosed as an unchanged instrument's does (runtime.switch_lab renamed); what Kelvin keeps of it
        follows (runtime.instrument_renamed). Not while Kelvin answers, a plan or the queue runs; not a trainee's.
        Past runs keep the name they were measured with. {ok, name, notes, instruments, versions}."""
        from ..discovery import rename_in_config
        old = request.path_params["name"]
        try:
            body = await request.json()
        except ValueError:
            body = {}
        new = str((body or {}).get("to") or "").strip() if isinstance(body, dict) else ""
        refused = needs_owner(body, "Renaming an instrument", owner=False)
        if refused:
            return refused
        if old not in runtime.lab.instruments:
            return error(404, "no instrument %r in the lab" % old)
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$", new):   # as the instrument's folder takes it (profiles.py)
            return error(400, "A name is letters, digits and _, starting with a letter (lockin_Vxx).")
        if new == old:
            return JSONResponse({"ok": True, "name": new, "notes": [], "instruments": runtime.instruments(),
                                 "versions": []})
        if new in runtime.lab.instruments:
            return error(409, "The lab has a %s already; choose another name." % new)
        problem = busy_problem() or ("The sequence is running; rename it once the sequence is paused."
                                     if runtime.queue.state in ("running", "pausing") else None)
        if problem:
            return error(409, problem)
        if runtime.lab_info.get("kind") != "file" or not lab_file.exists():
            return error(409, "Instruments are named in your lab config: there is none yet (Lab, Set up…).")
        by = "human (portal)"
        registry = lab_registry(lab_file.parent, runtime.collection)
        try:
            text = lab_file.read_text(encoding="utf-8")
            new_text = rename_in_config(text, old, new)
            cfg = load_lab_config(new_text, registry)
        except KeyError as e:
            return error(404, e.args[0])
        except ConfigError as e:
            return error(400, "The lab config has problems: " + "; ".join(e.errors[:4]))
        was, now = runtime.lab.config.instruments[old], cfg.instruments.get(new)
        same_place = now is not None and (now.address == was.address or   # a simulated one with no address of its own
                                          (was.address, now.address) == ("sim://" + old, "sim://" + new))
        if now is None or old in cfg.instruments or now.card != was.card or not same_place:
            return error(409, "The lab config changed meanwhile; open it in Lab setup, then rename %s again." % old)
        lab_name = runtime.lab.config.name
        off = settings.switched_off(lab_name)
        if old in off:   # switched off it stays, under its new name
            settings.set_switched_off(lab_name, [new if n == old else n for n in off])
        try:
            lab = await asyncio.to_thread(build_lab, new_text, None, 0, registry, settings.switched_off, True, True)
        except (AdapterError, OSError, ValueError, ConfigError) as e:
            settings.set_switched_off(lab_name, off)
            return error(400, "Kelvin could not open the lab with the new name: %s" % (str(e).splitlines()[0] if str(e) else e))
        tmp = lab_file.with_suffix(".tmp")
        tmp.write_text(new_text, encoding="utf-8")
        tmp.replace(lab_file)
        info = {"kind": "file", "path": str(lab_file), "error": None, "has_file": True}
        try:
            await asyncio.to_thread(runtime.switch_lab, lab, None, info, by, None, {new: old})
        except RuntimeError as e:   # a run started meanwhile: the lab config as it was, the lab as it is
            await asyncio.to_thread(lab.close)
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(lab_file)
            settings.set_switched_off(lab_name, off)
            return error(409, str(e))
        made = await asyncio.to_thread(runtime.config_changed, by, "renamed %s to %s" % (old, new), "renamed")
        notes = await asyncio.to_thread(runtime.instrument_renamed, old, new, by)
        # each person's data folder: their mounted sample's protection, watches and sequences (their chats' below)
        followed = 0
        folders = [nobody] if accounts is not None else []
        for person in (accounts.list() if accounts is not None else []):
            try:   # the folder they chose in Settings (kept as it is: only keys are encrypted), and their default
                chosen = json.loads(accounts.settings_path(person).read_text(encoding="utf-8")).get("data_dir")
            except (OSError, ValueError, AttributeError):
                chosen = None
            folders += [Path(chosen)] if isinstance(chosen, str) and chosen.strip() else []
            folders.append(accounts.data_dir(person))
        for folder in dict.fromkeys(folders):
            try:
                followed += bool(await asyncio.to_thread(runtime.renamed_in_folder, folder, old, new))
            except OSError:
                continue
        if followed:
            notes.append("It follows in %d other person%s data folder%s too." % (
                followed, "'s" if followed == 1 else "s'", "" if followed == 1 else "s"))
        # each person's folder on this computer: their devices' protection, recipes and chats waiting for a reading
        people = accounts.list() if accounts is not None else []
        roots = [Path(agent.store.root)] + [Path(accounts.chats_dir(a)) for a in people] + [home / "lab" / "chats"]             + ([Path(accounts.home) / "lab" / "chats"] if accounts is not None else [])   # nobody signed in's
        guarded: List[str] = []
        for root in dict.fromkeys(r.resolve() for r in roots if r.is_dir()):
            folder = agent.store if root == Path(agent.store.root).resolve() else ChatStore(root, create=False)
            try:
                guarded += await asyncio.to_thread(folder.instrument_renamed, old, new)
            except OSError:
                continue
        if guarded:
            notes.append("It follows in %s too." % "; ".join(dict.fromkeys(guarded)))
        agent.waker.renamed(old, new)
        settings.set_switched_off(runtime.lab.config.name, runtime.lab.switched_off)
        return JSONResponse({"ok": True, "name": new, "notes": notes, "instruments": runtime.instruments(),
                             "versions": [v["n"] for v in made]})

    async def instrument_open(request: Request) -> Response:
        """Open an instrument's folder, or its manual, on this computer."""
        name = request.path_params["name"]
        try:
            real_instrument(name)
            base = profiles.folder(home, name)
        except KeyError as e:
            return error(404, e.args[0])
        what = (await request.json()).get("what")
        if what == "manual":
            files = [base / n for n in ("manual.pdf", "manual.html") if (base / n).exists()]
            if not files:
                return error(404, "No manual for %s yet." % name)
            target = files[0]
        else:
            base.mkdir(parents=True, exist_ok=True)
            target = base
        try:
            open_path(target)
        except OSError as e:
            return error(500, "Could not open it: %s" % e)
        return JSONResponse({"ok": True})

    async def scan_view(request: Request) -> Response:
        """Find connected instruments. Only asks each instrument who it is."""
        problem = busy_problem(setup_too=True)
        if problem:
            return error(409, problem)
        try:
            found = await asyncio.to_thread(runtime.scan_found)
            return JSONResponse({"found": found, "survey": runtime.last_survey})
        except LabBusy as e:
            return error(409, str(e))
        except AdapterError as e:
            return error(503, str(e))

    async def card_for_found(request: Request) -> Response:
        """A person asks Kelvin to write the card for an instrument a scan found: {address, idn}, or {address,
        collection} for one that said nothing but the instrument collection knows by its USB ID (discovery.by_usb)."""
        body = await request.json()
        found = {"address": str(body.get("address") or ""), "idn": str(body.get("idn") or ""),
                 "collection": str(body.get("collection") or "")}
        if not found["idn"] and not found["collection"]:
            return error(400, "That instrument did not say who it is, so Kelvin can't look up its manual.")
        r = await asyncio.to_thread(write_card, found)
        if r.get("error"):
            return error(400, r["error"])
        source = (r.get("driver") or {}).get("url") or (r.get("manual") or {}).get("url")   # a driver's, or the manual
        return JSONResponse({k: r.get(k) for k in ("card_id", "model", "kind", "changed", "by")} |
                            {"manual_url": source})

    async def draft_view(request: Request) -> Response:
        """Add chosen instruments [{name, card, address}] to a lab config text (`base`), keeping what is there."""
        body = await request.json()
        items = []
        for it in body.get("items") or []:
            name, card, address = str(it.get("name") or "").strip(), str(it.get("card") or ""), str(it.get("address") or "").strip()
            if not name.isidentifier():
                return error(400, "%r is not a usable name (letters, digits and _ only)" % name)
            if not address:
                return error(400, "%s needs an address" % name)
            try:
                spec_card = runtime.script_cards().get(card)
            except KeyError:
                return error(400, "%s: choose a card" % name)
            item = {"name": name, "card": card, "address": address, "note": str(it.get("note") or "")[:60]}
            if it.get("from") in ("labview", "specialmeasure"):   # where its limits come from, said in the lab config
                item["from"] = it["from"]
            rates = it.get("rates")   # a Special Measure rack's ramp rates
            if isinstance(rates, dict):
                item["rates"] = {str(p): float(v) for p, v in rates.items() if str(p) in spec_card.params
                                 and isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0}
            limits = it.get("limits")   # from the lab's scripts: the values they use (the person reviews them)
            if isinstance(limits, dict):
                item["limits"] = {str(p): [float(v[0]), float(v[1])] for p, v in limits.items()
                                  if str(p) in spec_card.params and isinstance(v, (list, tuple)) and len(v) == 2
                                  and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v)}
            if isinstance(it.get("connection"), dict):   # the scripts' baud rate, line endings, timeout
                item["connection"] = {str(k): v for k, v in it["connection"].items()
                                      if k in ("baud_rate", "read_termination", "write_termination", "timeout_ms",
                                               "data_bits", "stop_bits", "parity", "query_delay")}
            items.append(item)
        base = str(body.get("base") or "")
        there = config_lists(base)   # in the config already (added twice, or found by a scan and in the scripts): kept once
        already = [{"item": k, "name": there[instrument_key(i)], "address": i["address"]}
                   for k, i in enumerate(items) if instrument_key(i) in there]
        text = add_to_config(base, items, runtime.script_cards())
        names = body.get("names")   # a Special Measure rack's channel names: name -> instrument.parameter
        if isinstance(names, dict):
            from ..discovery import add_names
            text = add_names(text, {str(k): str(v) for k, v in names.items()
                                    if str(k).isidentifier() and re.fullmatch(r"\w+\.\w+", str(v))})
        return JSONResponse({"yaml": text, "already": already})

    async def scripts_view(request: Request) -> Response:
        """The lab's own scripts, read (never run) to set the lab up the way it already works: {folder}, a folder that
        joins the lab's scripts folders (run_script runs the scripts in them from now on), read with the others (one
        script is read alone). Each instrument comes with its likely card, the limits from the values the scripts
        use, and who answers at its address now (asked as a scan asks)."""
        problem = busy_problem(setup_too=True)
        if problem:
            return error(409, problem)
        body = await request.json()
        folder = str(body.get("folder") or "").strip().strip('"').strip()
        if not folder:
            return error(400, "Choose the folder with your scripts.")
        folders = None
        if Path(folder).expanduser().is_dir():
            try:
                folders, _ = settings.lab_scripts_with((settings.lab_scripts or []) + [folder],
                                                       own=runtime.kelvin_folders())
            except ValueError as e:
                return error(400, str(e))
        try:
            found = await asyncio.to_thread(runtime.scripts_found, folders or folder)
            if folders:   # a person's choice, among the folders as they are now (one taken off meanwhile stays off):
                settings.add_lab_scripts(folder, own=runtime.kelvin_folders())   # run_script runs them from now on
        except (OSError, ValueError) as e:
            return error(400, str(e))
        return JSONResponse(found)

    async def labview_view(request: Request) -> Response:
        """The lab's LabVIEW, read (no VI is run, LabVIEW isn't needed) to switch the lab to Kelvin as it works now:
        {folder}. NI MAX's aliases and resources, the folder's projects and VIs; each instrument with its likely card,
        the limits from the values its VIs use and who answers at its address now (asked as a scan asks); each VI
        read, translated into a scan (viscan.py). One folder at a time, on the thread kept for that (409 meanwhile)."""
        problem = busy_problem(setup_too=True)
        if problem:
            return error(409, problem)
        body = await request.json()
        folder = str(body.get("folder") or "").strip()
        if not folder:
            return error(400, "Choose the folder with your LabVIEW projects and VIs.")
        try:
            return JSONResponse(await asyncio.wrap_future(runtime.labview_reads.submit(runtime.labview_found, folder)))
        except Underway as e:
            return error(409, str(e))
        except (OSError, ValueError) as e:
            return error(400, str(e))

    def limits_view(name: str) -> Dict[str, Any]:
        from .. import specialmeasure
        inst = runtime.lab.instruments[name]
        ic = runtime.lab.config.instruments[name]
        offer = specialmeasure.proposed(home, name, ic.address, ic.card) or {}   # its rack's, Kelvin having added it
        rows = [{"param": s.name, "label": s.title, "unit": s.unit, "drive": s.is_drive,
                 "vendor": list(s.limits) if s.limits else None,
                 "lab": list(ic.limits[s.name]) if s.name in ic.limits else None,
                 "safe": s.safe if isinstance(s.safe, (int, float)) and not isinstance(s.safe, bool) else None,
                 "rate": ic.rates.get(s.name), "proposed": (offer.get("limits") or {}).get(s.name),
                 "proposed_rate": (offer.get("rates") or {}).get(s.name)}
                for s in inst.card.params.values() if s.numeric and s.set_cmd is not None]
        rows.sort(key=lambda r: not r["drive"])   # what drives the sample first
        return {"instrument": name, "model": inst.card.model, "rows": rows,
                "reviewed": name not in runtime.lab.config.unreviewed(), "proposed": offer.get("from"),
                "editable": runtime.lab_info.get("kind") == "file" and lab_file.exists()}

    async def instrument_limits(request: Request) -> Response:
        """GET: an instrument's numeric settings, with the card's limits and the lab's, and what the lab's Special
        Measure rack proposes for one Kelvin added (proposed). POST {limits: {param: [low, high] or null}, rates:
        {param: per second or null}, reviewed}: change the lab's in the lab config, at once (a person's; no Kelvin tool
        reaches this). reviewed: the person checked them, so Kelvin's mark on an instrument it added goes."""
        name = request.path_params["name"]
        if name not in runtime.lab.instruments:
            return error(404, "no instrument %r in the lab" % name)
        if request.method == "GET":
            return JSONResponse(limits_view(name))
        if runtime.lab_info.get("kind") != "file" or not lab_file.exists():
            return error(409, "Limits are set in your lab config: there is none yet (Lab, Set up…).")
        body = await request.json()   # any time, a run or a chat going on too: the gate checks each change against them
        refused = needs_owner(body, owner=False)   # a trainee changes no limits; the PIN only for widening (below)
        if refused:
            return refused
        card = runtime.lab.instruments[name].card
        changes: Dict[str, Any] = {}
        for p, lim in (body.get("limits") or {}).items():
            spec = card.params.get(str(p))
            if spec is None or not spec.numeric or spec.set_cmd is None:   # the settings limits_view lists
                return error(400, "%s has no numeric setting %r" % (name, p))
            if lim is None:
                changes[spec.name] = None
                continue
            if not (isinstance(lim, (list, tuple)) and len(lim) == 2 and all(
                    isinstance(x, (int, float)) and not isinstance(x, bool) for x in lim) and lim[0] <= lim[1]):
                return error(400, "%s: give the lowest and the highest value, lowest first" % spec.title)
            changes[spec.name] = [float(lim[0]), float(lim[1])]
        rates: Dict[str, Any] = {}   # a drive Kelvin ramps itself: how fast (a Special Measure rack's, accepted here)
        for p, rate in (body.get("rates") or {}).items():
            spec = card.params.get(str(p))
            if spec is None or spec.ramp != "gate":
                return error(400, "%s has no setting %r that Kelvin ramps" % (name, p))
            if rate is not None and not (isinstance(rate, (int, float)) and not isinstance(rate, bool) and rate > 0):
                return error(400, "%s: give how fast it may ramp, per second, above 0" % spec.title)
            rates[spec.name] = None if rate is None else float(rate)
        reviewed = bool(body.get("reviewed"))
        try:
            from ..discovery import set_rates
            old = lab_file.read_text(encoding="utf-8")
            text = set_limits(old, name, changes, reviewed)
            text = set_rates(text, name, rates) if rates else text
            cfg = load_lab_config(text, lab_registry(lab_file.parent))   # a limit beyond the card's is refused here
        except KeyError as e:
            return error(404, e.args[0])
        except ConfigError as e:
            return error(400, "; ".join(e.errors[:3]))
        if config_widens("lab.yaml", old, text):   # narrowing never asks for the owner's PIN (safety.md)
            refused = needs_owner(body)
            if refused:
                return refused
        tmp = lab_file.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(lab_file)
        ic = runtime.lab.config.instruments[name]   # the running lab's: in force at once, no reconnecting
        ic.limits = dict(cfg.instruments[name].limits)
        if rates:
            ic.rates = dict(cfg.instruments[name].rates)
        if reviewed:
            ic.added_by = ""
        runtime.gate.log.write("limits", by="human (portal)", instrument=name,
                               limits={p: list(v) for p, v in ic.limits.items()}, reviewed=reviewed,
                               **({"rates": dict(ic.rates)} if rates else {}))
        made = await asyncio.to_thread(runtime.config_changed, "human (portal)",
                                       " ".join(str(body.get("why") or "").split())[:300], "limits")
        return JSONResponse(dict(limits_view(name), versions=[v["n"] for v in made]))

    async def wake_view(request: Request) -> Response:
        """DELETE: the person cancels the chat's wake-up (Kelvin would have continued it later)."""
        chat_id = request.path_params["chat_id"]
        try:
            store.load(chat_id)   # only the signed-in person's chats
        except KeyError as e:
            return error(404, e.args[0])
        return JSONResponse({"ok": agent.waker.cancel(chat_id)})

    async def media(request: Request) -> Response:
        """A picture or file kept with a chat: a plot look_at drew, a photo, PDF or data file the person attached."""
        from .store import MEDIA_TYPES
        name = request.path_params["name"]
        try:
            data = store.media(request.path_params["chat_id"], name)
        except KeyError as e:
            return error(404, e.args[0])
        return Response(data, media_type=MEDIA_TYPES[name.rsplit(".", 1)[-1]],
                        headers={"Cache-Control": "private, max-age=31536000, immutable"})   # named by its content

    async def attachments(request: Request) -> Response:
        """POST the file's bytes (X-File-Name: its name, URL-encoded): kept with the chat for the next message."""
        from urllib.parse import unquote
        chat_id = request.path_params["chat_id"]
        data = await request.body()
        if not data:
            return error(400, "The file is empty.")
        if len(data) > ATTACH_MAX:
            return error(413, "Kelvin takes files up to %d MB. For a bigger data file, give Kelvin its full path: it "
                              "imports it from there." % (ATTACH_MAX // 2 ** 20))
        try:
            store.load(chat_id)
            return JSONResponse(await asyncio.to_thread(agent.attach, chat_id,
                                                        unquote(request.headers.get("x-file-name", "")), data))
        except KeyError as e:
            return error(404, e.args[0])
        except ValueError as e:
            return error(400, str(e))

    async def hard_stop(chat_id: str, request: Request) -> None:
        """A typed STOP: this chat's answer and the lab's work, whoever started it, as the Stop for everything."""
        by = person(request)[:-1] + ", typed STOP)"
        stopped, declined = agent.stop_counted(chat_id, by)
        await own_thread(lambda: runtime.stop(by, ended=stopped, declined_before=declined))

    async def turn(request: Request) -> Response:
        chat_id = request.path_params["chat_id"]
        body = await request.json()
        text = str(body.get("text") or "").strip()
        if not text:
            return error(400, "Say something first.")
        if typed_stop(text):   # the lab stops now; the model is not asked
            try:
                store.load(chat_id)   # only the signed-in person's chats
            except KeyError as e:
                return error(404, e.args[0])
            await hard_stop(chat_id, request)
            said = [{"type": "note", "text": STOPPED}, {"type": "turn_end", "reason": "stopped"}]
            return Response("".join(json.dumps(e) + "\n" for e in said), media_type="application/x-ndjson",
                            headers={"Cache-Control": "no-store"})
        model = agent.model_key(str(body.get("model") or ""))   # "sonnet" works as well as "claudecode:sonnet"
        try:
            attached = agent.check_attachments(chat_id, body.get("attachments"))
        except KeyError:
            return error(400, "An attached file is no longer there: attach it again.")
        try:   # the chat read off the server's loop (a file Windows holds up), then claimed on it
            provider = agent.claim(chat_id, model, await asyncio.to_thread(store.load, chat_id))
        except Busy as e:
            return error(409, str(e))
        except (KeyError, ValueError) as e:
            return error(400, e.args[0])
        queue: asyncio.Queue = asyncio.Queue()
        unseen = unseen_pictures(provider, model.partition(":")[2], attached)

        async def emit(event: Dict[str, Any]) -> None:
            await queue.put(event)
            if unseen and event.get("type") == "turn_start":   # said at once, before the model answers
                await queue.put({"type": "note", "text": unseen})

        async def run() -> None:
            try:
                await agent.run_turn(chat_id, text, model, provider, emit, attachments=attached)
            finally:
                await queue.put(None)

        task = asyncio.ensure_future(run())  # keeps going if the browser disconnects
        tasks.append(task)
        task.add_done_callback(lambda t: tasks.remove(t) if t in tasks else None)

        async def events():
            while True:
                event = await queue.get()
                if event is None:
                    return
                # one event per line, ended by "\n" alone: U+2028, U+2029 and U+0085 (text from a paper, a reply
                # read as Latin-1) escaped, as some readers end a line at them too (the iPhone app's did)
                yield json.dumps(event, ensure_ascii=False).replace("\u2028", "\\u2028").replace(
                    "\u2029", "\\u2029").replace("\x85", "\\u0085") + "\n"

        return StreamingResponse(events(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    async def steer(request: Request) -> Response:
        """POST {text}: what the person wrote while Kelvin works on this chat; Kelvin reads it at its next step.
        409 when Kelvin isn't working on it (the portal then sends it as a new message)."""
        text = str((await request.json()).get("text") or "").strip()
        if not text:
            return error(400, "Say something first.")
        if len(text) > 20000:
            return error(400, "That message is too long.")
        if typed_stop(text):   # not for Kelvin's next step: now
            await hard_stop(request.path_params["chat_id"], request)
            return JSONResponse({"ok": True, "stopped": True, "message": STOPPED})
        if not agent.steer(request.path_params["chat_id"], text):
            return error(409, "Kelvin isn't working on this chat now: send it as a new message.")
        return JSONResponse({"ok": True})

    def stream_events(work: Any, leave_stops: bool = False) -> Response:
        """Run `work(emit)` to the end even if the browser goes away (leave_stops: until it does); stream its events
        as NDJSON."""
        queue: asyncio.Queue = asyncio.Queue()

        async def run() -> None:
            try:
                await work(queue.put)
            finally:
                await queue.put(None)

        task = asyncio.ensure_future(run())
        tasks.append(task)
        task.add_done_callback(lambda t: tasks.remove(t) if t in tasks else None)

        async def events():
            ended = False
            try:
                while True:
                    event = await queue.get()
                    if event is None:
                        ended = True
                        return
                    yield json.dumps(event, ensure_ascii=False) + "\n"
            finally:
                if leave_stops and not ended and not task.done():   # the browser went before the end: nobody
                    task.cancel()                                    # reads what the work would say

        return StreamingResponse(events(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    later: Dict[str, Dict[str, Any]] = {}   # a person's actions answered before they ended (soon), by id

    async def soon(work: Any) -> Response:
        """A person's action that may wait for a person's answer (the queue's approval card, which a phone may answer
        hours later): its own answer when it ends within SOON_S, else at once 202 {later, message}, and
        /api/later/{later} gives its answer once it has one. A request is never held open for a person's answer: one
        took one of the browser's six connections to Kelvin for as long, and with a chat's answer or two streaming
        and the polls, Stop and Approve queued behind them in silence."""
        task = asyncio.ensure_future(work)
        done, _ = await asyncio.wait({task}, timeout=SOON_S)
        if done:
            return task.result()
        now = time.time()
        for key in [k for k, v in later.items() if v["task"].done() and now - v.get("ended", now) > LATER_KEEP_S]:
            later.pop(key, None)
        job = secrets.token_hex(8)
        later[job] = entry = {"task": task}
        tasks.append(task)

        def ended(t: asyncio.Future) -> None:
            entry["ended"] = time.time()
            if t in tasks:
                tasks.remove(t)
        task.add_done_callback(ended)
        return JSONResponse({"later": job, "message": "Waiting for a person's answer: the approval card is up in "
                                                      "the Lab panel."}, status_code=202)

    async def later_view(request: Request) -> Response:
        """GET: how an action soon answered at once ended: {done: false} while it goes on, then {done: true, status,
        body}, the answer it would have given. 404: no such action (Kelvin restarted meanwhile)."""
        entry = later.get(request.path_params["job"])
        if entry is None:
            return error(404, "Kelvin no longer knows that request (it may have restarted): look at the Sequence.")
        task = entry["task"]
        if not task.done():
            return JSONResponse({"done": False})
        try:
            res = task.result()
            body = json.loads(bytes(res.body).decode("utf-8"))
            status = res.status_code
        except Exception as e:   # said in words, never a bare failure
            body, status = {"error": "it failed: %s" % (str(e) or e.__class__.__name__)}, 500
        return JSONResponse({"done": True, "status": status, "body": body})

    async def analysis_auto(request: Request) -> Response:
        """POST {run, chat, model, again}: the Analysis pane's subagent on one dataset (analyst.py): the model (the
        message box's, as the chat may use it) reads the run and decides by itself how to process and show it,
        streamed as NDJSON: each step it takes, each figure it draws, then which it keeps and one line on what they
        show. It only reads, and stops when the pane does (another dataset picked, the page closed). What it found
        is told again while the run is unchanged, unless again. With no model, the run as measured."""
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not str(body.get("run") or "").strip():
            return error(400, "send {run, chat, model}: the dataset to analyze")
        try:
            chat, model = agent.analyst_for(str(body.get("chat") or ""), str(body.get("model") or ""))
        except KeyError as e:
            return error(404, e.args[0] if e.args else "no such chat")
        except ValueError as e:
            return error(400, str(e))
        run = str(body["run"]).strip()
        again = body.get("again") is True
        return stream_events(lambda emit: agent.analyze_dataset(chat, run, model, emit, again), leave_stops=True)

    async def compare(request: Request) -> Response:
        """Several models answer one message side by side (reading the lab only)."""
        chat_id = request.path_params["chat_id"]
        body = await request.json()
        text = str(body.get("text") or "").strip()
        if not text:
            return error(400, "Say something first.")
        models = body.get("models") if isinstance(body.get("models"), list) else []
        try:
            attached = agent.check_attachments(chat_id, body.get("attachments"))
        except KeyError:
            return error(400, "An attached file is no longer there: attach it again.")
        try:   # the chat read off the server's loop, as for one model
            lanes = agent.claim_compare(chat_id, models, await asyncio.to_thread(store.load, chat_id))
        except Busy as e:
            return error(409, str(e))
        except (KeyError, ValueError) as e:
            return error(400, e.args[0])
        return stream_events(lambda emit: agent.run_compare(chat_id, text, lanes, emit, attached))

    async def choose(request: Request) -> Response:
        body = await request.json()
        try:
            return JSONResponse(await agent.choose_off_loop(request.path_params["chat_id"], int(body.get("index", -1))))
        except Busy as e:
            return error(409, str(e))
        except KeyError as e:
            return error(404, e.args[0] if e.args else "no such chat")
        except (TypeError, ValueError) as e:
            return error(400, str(e))

    async def second_opinion(request: Request) -> Response:
        """Another model reviews the chat's latest answer, checking the lab's records. {recheck: true}: the model
        checks the findings of the second opinion the answer has."""
        body = await request.json()
        try:
            review = agent.recheck_review if body.get("recheck") else agent.review_answer
            opinion = await review(request.path_params["chat_id"], str(body.get("model") or ""))
        except Busy as e:
            return error(409, str(e))
        except KeyError as e:
            return error(404, e.args[0] if e.args else "no such chat")
        except ValueError as e:
            return error(400, str(e))
        except asyncio.TimeoutError:
            return error(504, "The reviewer did not answer within 5 minutes.")
        except Exception as e:   # its service said no: in the service's words, never a key
            return error(502, "The reviewer could not answer: %s" % agent.failure(str(body.get("model") or ""), e))
        return JSONResponse(opinion)

    async def stop(request: Request) -> Response:
        """{chat_id}: stop that chat's answer (and the lab's work when it is that chat's call working the lab). {}: the
        Stop for everything: every chat's answer and the lab's work (its ramp or run, the queue, open approvals), also
        when no chat is answering, as a queue runs by itself. {chat_id, lab: true}: that chat's answer and the lab's
        work (a typed STOP); {lab: true}: the lab's work alone, every chat answering on.

        Only a body that names no chat at all is the Stop for everything. A chat_id that names none (null, "") stops
        nothing: it once stopped every chat's answer, another chat's 2-hour run and the queue, when a person pressed Esc
        in the portal's old console on a command waiting for a slow instrument."""
        try:
            body = await request.json()
        except ValueError:
            body = {}
        body = body if isinstance(body, dict) else {}
        chat_id, lab = body.get("chat_id"), bool(body.get("lab"))
        everything = "chat_id" not in body and not lab
        by = person(request)   # whose Stop: every card it declines says so (runtime.stop_by)
        stopped, declined = agent.stop_counted(None, by) if everything else \
            agent.stop_counted(str(chat_id), by) if chat_id else (False, 0)
        if everything or lab:
            before = queue_now()
            # one Stop, one record: what the chats' part of it ended and declined is counted there too (a Stop that
            # declined a chat's card was recorded "with nothing going to stop"); a chat's answer it ended counts as work
            # it stopped, so its card says what is still on (runtime.stop)
            # reason: the person's why, when the page or a client sends one: kept with the Stop (Adeyemi, Q060)
            await own_thread(lambda: runtime.stop(by, ended=bool(stopped), declined_before=declined,
                                                  reason=str(body.get("reason") or "")))
            stopped = True
            tell_later(person_notices.stop_said(before, runtime.queue_started_by), before.get("items"))
            still = await own_thread(runtime.still_after_stop)
            return JSONResponse({"ok": True, "message": NOT_YET % still if still else STOPPED,
                                 "ended": not still})
        if not chat_id:
            return JSONResponse({"ok": False, "message": "Nothing stopped: no conversation was named. The lab's work "
                                                         "stops with {lab: true}, everything with {}."})
        return JSONResponse({"ok": stopped, "message": ""})

    async def safe_view(request: Request) -> Response:
        """POST: a person's Bring to safe (runtime.bring_to_safe): what runs stops, and every instrument goes to the
        safe values its card declares. People only: no agent tool reaches this. A watch-only phone can't."""
        if role_of(request) == "watch":
            return error(403, "This phone can watch, not act. Use the Kelvin computer, or Hands on the sample.")
        lines = await own_thread(runtime.bring_to_safe, person(request))
        return JSONResponse({"ok": True, "lines": lines})

    async def incident(request: Request) -> Response:
        """The card Kelvin shows after a restart that left something behind (outputs on, runs or a queue cut short).
        POST {action: "safe"}: the outputs still on go to safe; {action: "dismiss"}: the card goes."""
        action = str((await request.json()).get("action") or "")
        if action == "safe":
            if role_of(request) == "watch":
                return error(403, "This phone can watch, not act. Use the Kelvin computer, or Hands on the sample.")
            lines = await own_thread(runtime.incident_safe, person(request))
            return JSONResponse({"ok": True, "lines": lines})
        if action == "dismiss":
            if runtime.operating:   # the guard lets the card's safe through while Claude works the screen, not this
                return error(423, OPERATING)
            await asyncio.to_thread(runtime.dismiss_incident, person(request))
            return JSONResponse({"ok": True})
        return error(400, "action is safe or dismiss")

    async def approval(request: Request) -> Response:
        """POST {approve, reason?, approver: {name, password}, pin}: a person's answer, with their reason if they gave
        one. With the lab's roles, a trainee's yes takes an operator's or the owner's password, or the owner's PIN (403
        {approver: true} asks for them)."""
        body = await request.json()
        if body.get("approve") and role_of(request) == "watch":
            return error(403, "This phone can watch and decline, not approve. Approve on the Kelvin computer.")
        if body.get("fix") is not None:   # Fix it: the card declined, then the fix as the person's own gated set
            if role_of(request) == "watch":
                return error(403, "This phone can watch and decline, not change settings. Use the Kelvin computer.")
            try:   # with the reason in the card's box, as a Decline keeps it
                said = await own_thread(runtime.answer_with_fix, request.path_params["request_id"], body.get("fix"),
                                        person(request), *channel(request), str(body.get("reason") or ""))
            except ValueError as e:
                return error(400, str(e))
            return JSONResponse(said, status_code=200 if said.get("ok") else 409)
        try:
            # on a thread of its own (own_thread): a decline only makes the lab safer, and never waits for one of
            # the server's shared threads (every one of them was once held by polls on a stalled data folder)
            # reason: the person's own why from the card's box, kept with the answer and said to whoever asked
            ok = await own_thread(runtime.answer, request.path_params["request_id"], bool(body.get("approve")),
                                  person(request), *channel(request), body.get("approver"), body.get("pin"), "",
                                  str(body.get("reason") or ""))
        except PermissionError as e:   # a trainee's yes, not confirmed (accounts.LabRoles.vouch)
            title = getattr(runtime.approver, "title_of", lambda _: None)(request.path_params["request_id"])
            sop = runtime.sop_card(title) or {}
            return JSONResponse({"error": str(e), "approver": True, "approvers": runtime.roles.approvers(),
                                 "pin_set": bool(runtime.owner and runtime.owner.is_set),
                                 "owner": runtime.owner_said(),   # its Ask, as the PIN prompt's
                                 # what the trainee changed of a procedure's step, first in the confirm (F076)
                                 "changed": changed_said(sop), "request": request.path_params["request_id"]},
                                status_code=403)
        return JSONResponse({"ok": ok}, status_code=200 if ok else 409)

    def changed_said(sop: Dict[str, Any]) -> str:
        """What a person changed of a procedure's step, first on its card and in the confirm: "The trainee changed:
        setup.tc.setpoint: 18 → 20" ("" for none)."""
        if not sop.get("changed"):
            return ""
        who = "The trainee" if sop.get("role") == "trainee" else (sop.get("by") or "The person")
        return "%s changed: %s" % (who, "; ".join(sop["changed"]))

    async def confirm_ask(request: Request) -> Response:
        """POST: a trainee's Ask <owner> to confirm a waiting card: the owner is told, and the card stays open for
        their name and password at it (runtime.confirm_ask). Changes nothing else."""
        try:
            said = await asyncio.to_thread(runtime.confirm_ask, request.path_params["request_id"], person(request))
        except KeyError as e:
            return error(409, str(e.args[0] if e.args else e))
        return JSONResponse({"ok": True, "message": said})

    state_now: Dict[str, Any] = {"task": None, "loop": None, "last": None}

    async def state_once(fresh: List[str]) -> Dict[str, Any]:
        """runtime.ui_state for the Lab panel's poll, one at a time: a poll that comes while one is under way waits
        for it (STATE_WAIT_S at most), then gets the last one. Polls on a data folder that stalled once held every one
        of the server's shared threads, and a person's Got it, approval answers and queue edits waited behind them."""
        import copy
        loop = asyncio.get_running_loop()
        task = state_now["task"]
        if task is None or task.done() or state_now["loop"] is not loop:
            task = state_now["task"] = asyncio.ensure_future(asyncio.to_thread(runtime.ui_state, fresh))
            state_now["loop"] = loop
        try:
            data = await asyncio.wait_for(asyncio.shield(task), STATE_WAIT_S)
        except asyncio.TimeoutError:
            if state_now["last"] is None:
                data = await asyncio.shield(task)
            else:
                return copy.copy(state_now["last"])
        state_now["last"] = data
        return copy.copy(data)

    stamps: Dict[str, Dict[str, Any]] = {}

    async def stamp_once(name: str, fn: Callable[[], Any]) -> Any:
        """A file's stamp each poll sends (the chats', Home's, the lab memory's): read on a thread of its own, one at a
        time for each, waited for STAMP_WAIT_S at most, then the last one read. Every poll once held one of the
        server's shared threads in a look at a stalled data folder: thirty viewers held all twelve, and every change
        a person made through them (the queue's Pause, an add) waited past the browser's own patience."""
        loop = asyncio.get_running_loop()
        slot = stamps.setdefault(name, {"task": None, "loop": None, "last": None})
        task = slot["task"]
        if task is None or task.done() or slot["loop"] is not loop:
            task = slot["task"] = asyncio.ensure_future(side_thread(fn))
            slot["loop"] = loop
        try:
            slot["last"] = await asyncio.wait_for(asyncio.shield(task), STAMP_WAIT_S)
        except Exception:   # still reading (a stalled share), or it failed: the last one, which changes nothing
            pass
        return slot["last"]

    def marked(card: Dict[str, Any]) -> Dict[str, Any]:
        """A waiting card with what the trainee changed of a procedure's step (first on it), and who asked the owner
        to confirm it (confirm_ask)."""
        sop = runtime.sop_card(card.get("title")) or {}
        changed = changed_said(sop)
        asked = runtime.confirm_asks.get(str(card.get("id")))
        if not changed and not asked:
            return card
        from ..accounts import closed
        return dict(card, changed=changed or None, asked="%s said yes and asked %s to confirm (at %s)" % (
            asked["by"], closed(runtime.owner_said()), asked["at"]) if asked else None)

    async def state(request: Request) -> Response:
        fresh = [n for n in str(request.query_params.get("fresh") or "").split(",") if n][:20]   # rows just opened
        data = await state_once(fresh)   # may read instruments and files: one at a time, never a pile of them
        data["active"] = agent.active
        data["answering"] = agent.answering()   # every chat answering now: the portal marks them
        data["wakes"], data["woke"] = agent.waker.view(), agent.waker.latest()
        data["ask_scripts"] = setup.first and settings.lab_scripts is None   # the first setup: the lab's scripts?
        from ..cardlang import shown   # each card also as this person reads it (Settings → Display), for the phone too
        data["pending"] = [marked(shown(p, settings.card_language)) for p in data.get("pending") or []]
        # the Lab panel reloads the lab's memory when it changes: its file's stamp, read never on the portal's loop
        data["lab_memory"] = await stamp_once("lab_memory", runtime.lab_memory_stamp)
        data["team"] = team.last   # the team chat's newest message: the portal marks what you haven't read
        data["chats"] = await stamp_once("chats", store.stamp)   # the sidebar reloads when a chat is made elsewhere
        data["home"] = await stamp_once("home", runtime.home_board.stamp)   # Home reloads its blocks when they change
        data["hub_terms"] = hub.brief() if HUB_SHARING else None   # the hub waits for its new terms before sharing
        return JSONResponse(data)

    async def home_view(request: Request) -> Response:
        """The person's Home (homeboard.py). GET: {blocks, changed}. POST {op: clear}: every unpinned block taken
        off."""
        board = runtime.home_board
        if request.method == "GET":
            return JSONResponse(await asyncio.to_thread(board.view))
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or body.get("op") != "clear":
            return error(400, "send {op: clear}")
        try:
            going = [b for b in await asyncio.to_thread(board.blocks) if not b.get("pinned")]
            n = await asyncio.to_thread(board.clear)
        except OSError as e:
            return error(500, str(e))
        if going:   # the chats whose blocks went, told (notices.py), and only the chats that may see them
            await asyncio.to_thread(agent.notices.tell, "You cleared Home: %s." % ", ".join(
                "'%s'" % b["title"] for b in going[:6]) + (" and %d more" % (len(going) - 6) if len(going) > 6 else ""),
                [b.get("chat") for b in going], "home", False, await asyncio.to_thread(home_work, going[:6]))
        return JSONResponse(dict(await asyncio.to_thread(board.view),
                                 message="%d block%s taken off Home" % (n, "" if n == 1 else "s")))

    async def home_block(request: Request) -> Response:
        """A person's change to a block on Home: POST {pin: bool}, or {tick: item index, done: bool} on a checklist;
        DELETE takes the block off. Answers Home as it is then."""
        board, ref = runtime.home_board, request.path_params["block_id"]
        said = ""   # the change in words, for the chat that put the block there (notices.py)
        try:
            if request.method == "DELETE":
                block = await asyncio.to_thread(board.remove, ref)
                said = "You took '%s' off Home." % block["title"]
            else:
                body = await request.json()
                if not isinstance(body, dict):
                    return error(400, "send {pin} or {tick, done}")
                if "pin" in body:
                    block = await asyncio.to_thread(board.pin, ref, bool(body["pin"]))
                    said = "You pinned '%s' on Home." % block["title"] if block.get("pinned") else ""
                elif "tick" in body:
                    i, done = int(body["tick"]), bool(body.get("done", True))
                    block = await asyncio.to_thread(board.tick, ref, i, done)
                    said = "You %s '%s' in '%s' on Home." % ("ticked" if done else "unticked",
                                                             block["items"][i]["text"], block["title"])
                else:
                    return error(400, "send {pin} or {tick, done}")
            if said:
                await asyncio.to_thread(agent.notices.tell, said, [block.get("chat")], "home", False,
                                        await asyncio.to_thread(home_work, [block]))
        except KeyError as e:
            return error(404, str(e.args[0]))
        except (ValueError, TypeError) as e:
            return error(400, str(e))
        except OSError as e:
            return error(500, str(e))
        return JSONResponse(await asyncio.to_thread(board.view))

    async def scripts_folder(request: Request) -> Response:
        """The folders of the scripts the lab runs its instruments with (Settings → Your lab's scripts, the first
        setup's question, the first start): POST {folder} adds one, and the setup reads the lab's scripts folders
        (never runs them) for the names, settings and values the lab uses, and for instruments the scan can't tell
        ({scripts, instruments, now} in all); {add: folder} only adds one (Settings, which shows none of that). An
        add keeps its folder among the folders as they are then: one taken off while it read stays off. {folder:
        ""}: there are none (not asked again). {remove: folder} takes one off; {folders: [...]} names them all. Each
        answers {ok, folders, folded}: the same folder twice is kept once and one inside another is left out
        (folded: what was, in words). GET: {folders}."""
        if request.method == "GET":
            return JSONResponse({"folders": settings.lab_scripts or []})
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return error(400, "send {folder}, {add}, {remove} or {folders}")
        if "remove" in body:
            try:
                return JSONResponse({"ok": True, "folders": settings.remove_lab_scripts(str(body["remove"] or "")),
                                     "folded": []})
            except KeyError as e:
                return error(400, e.args[0])
        if "add" in body:
            try:
                folders, said = settings.add_lab_scripts(body["add"], own=runtime.kelvin_folders())
            except ValueError as e:
                return error(400, str(e))
            return JSONResponse({"ok": True, "folders": folders, "folded": said})
        if "folders" in body:
            if not isinstance(body["folders"], list):
                return error(400, "folders is a list of folders")
            try:
                folders, said = settings.set_lab_scripts(body["folders"], own=runtime.kelvin_folders())
            except ValueError as e:
                return error(400, str(e))
            return JSONResponse({"ok": True, "folders": folders, "folded": said})
        folder = str(body.get("folder") or "").strip().strip('"').strip()
        if not folder:
            settings.set_lab_scripts([])
            return JSONResponse({"ok": True, "now": False, "folders": [], "folded": []})
        try:
            own = runtime.kelvin_folders()
            folders, _ = settings.lab_scripts_with((settings.lab_scripts or []) + [folder], own)   # refused before a read
            answer = await asyncio.to_thread(setup.use_scripts, folders)
            folders, said = settings.add_lab_scripts(folder, own)
        except (OSError, ValueError) as e:
            return error(400, str(e))
        return JSONResponse(dict(answer, ok=True, folder=folder, folders=folders, folded=said))

    async def approval_mode(request: Request) -> Response:
        """Ask before every drive increase, or auto-approve low-risk ones. People only: no agent tool reaches this."""
        if request.method == "POST":
            body = await request.json()
            try:
                return JSONResponse(await asyncio.to_thread(lambda: runtime.set_approval_mode(
                    str(body.get("mode")), "human (portal)", pin=body.get("pin"))))
            except RoleRefused as e:   # the lab's roles: not a trainee's, PIN or not
                return JSONResponse({"error": str(e), "role": "trainee"}, status_code=403)
            except NoOwnerPin as e:   # none set: said, never a PIN asked for that nothing could match
                return JSONResponse({"error": str(e), "no_pin": True}, status_code=403)
            except PermissionError as e:   # the lab owner's PIN (accounts.OwnerPin), the owner named
                return pin_refused(str(e))
            except ValueError as e:
                return error(400, str(e))
        return JSONResponse(runtime.approval_mode())

    async def settings_view(request: Request) -> Response:
        if request.method == "POST":
            was_on = collection_on() is not None
            sharing_was = (settings.get("hub_share"), settings.get("hub_old_runs"))
            try:
                values = await request.json()
                if isinstance(values, dict) and not edition.own_keys():   # the app takes no API keys
                    values = {k: v for k, v in values.items() if k not in OWN_KEYS}
                if was_on and isinstance(values, dict) and "collection" in values and \
                        str(values["collection"]).strip().lower() in ("off", "false", "0", "no"):
                    stranded = collection_only()   # the lab's instruments only the collection has a card for
                    if stranded:   # said, naming them, and nothing changed (review of 0.3.45, 6.3)
                        names, cards = sorted(stranded), sorted(set(stranded.values()))
                        return error(409, "%s %s the instrument collection's %s %s, which Kelvin doesn't have itself: "
                                          "with the collection switched off, %s would be left out of your lab from its "
                                          "next start. Make your lab's version of %s first (Lab, Cards…, Make your "
                                          "version), or leave the collection on." % (
                                              and_list(names), "uses" if len(names) == 1 else "use",
                                              "card" if len(cards) == 1 else "cards", and_list(cards),
                                              "it" if len(names) == 1 else "they",
                                              "it" if len(cards) == 1 else "them"))
                settings.update(values)
            except ValueError as e:
                return error(400, str(e))
            configure_notifications()
            configure_literature()
            if collection_on() is not None and not was_on and loop_ref.get("collection") is not None:
                loop_ref["collection"].set()   # switched on: fetch it now
            agent.providers = make_providers(settings, signin) if providers is None else providers
            relay_wake()   # phones through the hub may have been switched on or off
            if (settings.get("hub_share"), settings.get("hub_old_runs")) != sharing_was:
                hub_wake()   # sharing switched on or off (off: what was shared goes from the hub), or older runs
        models = await agent.models()
        return JSONResponse(dict(defaults_of(models), settings=settings.public(), models=models))

    async def run_data(request: Request) -> Response:
        """What the browser needs to plot a run: axes (outer first), scalar columns, the last trace per
        trace column, and the automatic analysis."""
        run_id = request.path_params["run_id"]
        try:
            rec = await asyncio.to_thread(lambda: rundata.load(runtime._run_dir(run_id)))
            rows = rec.rows
            cols = runtime._columns(rec)
        except (KeyError, OSError, ValueError) as e:
            return error(404, str(e))
        # its assessment and next step as the run stands, the fits kept and accepted since, as its reports and the chat
        # say them (Kenji's two fits kept, and the Analysis pane still said 'fit them (fit_run)')
        analysis = await asyncio.to_thread(runtime.run_analysis, run_id, rec.analysis)
        from ..analysis import real_time   # a time plan's points at the time each was read, as its fit is drawn
        rows = real_time(rows, cols["axes"])[0]
        axes = [{"key": a["key"], "unit": a["unit"]} for a in cols["axes"]]
        scalars = [{"key": m["key"], "unit": m["unit"]} for m in cols["measures"] if m["kind"] == "scalar"]
        traces = []
        for m in cols["measures"]:
            if m["kind"] != "trace" or not rows or not isinstance(rows[-1].get(m["key"]), list):
                continue
            ys = rows[-1][m["key"]]
            xs, ys = plot_points(trace_x(rows[-1], m["key"], len(ys)), ys, TRACE_POINTS)
            traces.append({"key": m["key"], "unit": m["unit"], "x": xs, "y": ys, "x_unit": m.get("x_unit", ""),
                           "row": len(rows) - 1})
        meta = rec.meta
        keys = [a["key"] for a in axes] + [m["key"] for m in scalars]

        def plain(v: Any) -> Any:   # JSON has no NaN or infinity
            return None if isinstance(v, float) and not math.isfinite(v) else v
        return JSONResponse({"run_id": run_id, "plan": run_id.split("-", 2)[-1], "axes": axes, "scalars": scalars,
                             "rows": [{k: plain(r.get(k)) for k in keys} for r in rows], "traces": traces,
                             "analysis": analysis,
                             "plan_text": rec.plan_text,
                             "meta": {k: meta.get(k) for k in ("status", "reason", "points", "planned_points",
                                                                "duration_s", "warnings")},
                             "files": [f for f in await asyncio.to_thread(runtime.run_files, run_id)   # this computer's
                                       if role_of(request) == "owner" or not f.get("view")]})

    async def live(request: Request) -> Response:
        """The running (or last) plan's rows since `since`, for the runs pane."""
        try:
            since = max(0, int(request.query_params.get("since", "0")))
        except ValueError:
            since = 0
        return JSONResponse({"live": runtime.live_view(since)})

    async def runs(request: Request) -> Response:
        """GET ?limit=<n>: the latest runs (20; the Analysis panel's run picker asks for more), each run of unshared
        work marked unshared. ?chat=<id>: only those that chat's model may see (the Analysis pane, whose work goes
        into that chat), or with no chat named, the shared ones."""
        try:
            limit = max(1, min(int(request.query_params.get("limit") or 20), 200))
        except ValueError:
            limit = 20
        seen = chat_viewer(request.query_params.get("chat")) if "chat" in request.query_params else None
        with runtime.viewing(seen):
            listed = await asyncio.to_thread(runtime.runs_index, limit)
        return JSONResponse({"runs": listed})

    def chat_viewer(chat_id: Any, person: bool = False) -> Viewer:
        """Who sees the lab's runs in a portal view tied to a chat: that chat's model (person: the person in it),
        inside its project; with no chat, or one that is gone, the shared runs only."""
        try:
            return agent.viewer_for(store.load(str(chat_id)), person=person) if chat_id else Viewer()
        except KeyError:
            return Viewer()

    async def stop_run(request: Request) -> Response:
        """Stop the run in progress. {queue: true}: the queue too, nothing else starts after this scan. With no run in
        progress while the queue runs (between its scans: a step's wait or settle), the queue's stop: a phone's Stop
        there did nothing, and the queue went on to the next scan. {reason}: the person's why, kept with the Stop as
        /api/stop keeps it (Adeyemi, Q060)."""
        try:
            body = await request.json()
        except ValueError:
            body = {}
        body = body if isinstance(body, dict) else {}
        with_queue, by, reason = body.get("queue"), person(request), str(body.get("reason") or "")
        before = queue_now()   # what ran, for the chats the stop concerns

        def stopping() -> bool:
            if with_queue:
                runtime.stop(by, reason=reason)
                return True
            if runtime.stop_run(by, reason=reason):
                return True
            if runtime.queue.state in ("running", "pausing"):   # between its scans
                runtime.stop(by, reason=reason)
                return True
            return False
        stopped = await own_thread(stopping)
        if stopped:
            tell_later(person_notices.stop_said(before, runtime.queue_started_by), before.get("items"))
        return JSONResponse({"ok": stopped})

    async def queue(request: Request) -> Response:
        """GET: the scan queue (the portal's Sequence). POST {op, ...}: a person's change to it, answered with the
        queue and a message (400 {error} when refused). start asks for the queue's approval as usual: answered once
        it is, or at once with 202 {later} while its card waits for a person (soon). {op: fields, item} changes
        nothing: the item as written, as its mapping ({item, kind, fields}), for the step row to show a step in its
        fields. The Sequence's own: rename {name}; skip {item} (a
        waiting item won't run, the running one ends and the queue goes on); duplicate {item}; params {item, params:
        {name: value | null}} for a script, or {item, wait: seconds} / {item, set: {instr.param: value | null}} for a
        step; ladder {items: [ids], key, values: [...]} (one copy of the items per value, appended)."""
        if request.method == "GET":
            return JSONResponse(await side_thread(runtime.queue_view))
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return error(400, "send {op, ...}")
        op, by = str(body.get("op") or ""), "human"
        if role_of(request) == "client":   # a person's own Python (labharness.client): its own ops, said as its own
            if op not in CLIENT_QUEUE_OPS:
                return error(403, "the client API changes the queue with %s; the rest is the Sequence's, in the "
                                  "portal" % ", ".join(CLIENT_QUEUE_OPS))
            by = person(request)
        item = body.get("item")
        if op == "fields":   # changes nothing, so no one hears of it
            try:   # never on the portal's own loop: the queue's lock may wait on its file (every request with it)
                return JSONResponse(await side_thread(runtime.queue_fields, item))
            except KeyError as e:
                return error(404, e.args[0] if e.args else "no such queue item")
        before = await side_thread(runtime.queue_view)   # what it was, for the change in words (notices.py)

        def persons(fn: Any, *args: Any) -> str:
            """A person's change, beside whatever Kelvin does (the check may read an instrument): filed under no
            chat, never under the one whose call changes the lab meanwhile."""
            with runtime.attributed({}):
                return fn(*args)

        async def answered(msg: str, ok: bool) -> Response:
            """The queue as it is after the change, with the change said to the chats it concerns."""
            if not ok:
                return error(400, msg)
            after = await side_thread(runtime.queue_view)
            said = person_notices.queue_said(op, body, before, after, runtime.queue_started_by)
            block_id = body.get("from_block") if op == "add" else None
            taken = None
            if said and block_id:   # a block's button on Home: the chat that put it there hears it was taken
                taken = next((b for b in await side_thread(runtime.home_board.blocks) if b["id"] == block_id),
                             None)
                if taken is not None:
                    where = said[0][len("You added "):].split(" ")[0]   # its number in the sequence, "#6"
                    said = ("You added '%s' from Home to the sequence as %s." % (taken["title"], where),
                            [taken.get("chat")], False)
            if said:   # the blocks it names, whoever's they are: heard only by the chats that may see them
                whose = work_named(said[0], list(before.get("items") or []) + list(after.get("items") or []))
                whose += await side_thread(home_work, [taken] if taken is not None else [])
                await side_thread(agent.notices.tell, said[0], said[1], "sequence", said[2], whose)
            return JSONResponse(dict(after, message=msg))

        async def started() -> Response:
            msg = await side_thread(runtime.queue_start, by)
            return await answered(msg, msg.startswith("queue started"))
        if op == "add":
            pos = body.get("position")
            try:
                pos = int(pos) if pos else None
            except (TypeError, ValueError):
                return error(400, "position is a number in the sequence")
            msg = await side_thread(persons, runtime.queue_add, str(body.get("text") or ""),
                                          pos, str(body.get("note") or ""), by,
                                          bool(body.get("then_pause")))
            ok = not msg.startswith("not added")
        elif op == "then_pause":   # {item, value}: the queue pauses after it, or no longer does
            try:
                found = await side_thread(runtime.queue.set_then_pause, item, bool(body.get("value", True)))
                msg, ok = "the queue %s after %s" % ("pauses" if found.then_pause else "goes on", found.name), True
            except KeyError as e:
                msg, ok = e.args[0], False
        elif op == "edit":
            msg = await side_thread(persons, runtime.queue_edit, item, str(body.get("text") or ""), by)
            ok = not msg.startswith("not changed")
        elif op in ("move", "remove", "again", "clear"):
            msg = await side_thread(runtime.queue_change, op, item, body.get("position"), by)
            ok = not msg.startswith(("not changed", "unknown"))
        elif op == "start":   # its approval card may wait for a person for hours: never a request held open meanwhile
            return await soon(started())
        elif op == "run":   # {text}: a person's Run of a plan, step or script item, as the Runs panel's (run_now)
            text = str(body.get("text") or "")
            if not text.strip():
                return error(400, "send {op: run, text}: a plan, a step or a script item")
            return await run_now(runtime.queue_run_now, [text], False, by)
        elif op == "pause":   # {want}: the state the Sequence's Pause showed, "running" (Pause) or "pausing" (Pausing…,
            # whose second press takes the pause back): a queue no longer in it is left as it is, 409 saying why
            want = body.get("want")
            try:
                msg = await side_thread(runtime.queue_pause, by, None if want is None else str(want))
            except ValueError as e:
                return error(400, str(e))
            if msg.startswith("not changed"):
                return error(409, msg)
            ok = True
        elif op == "on_error":
            try:
                await side_thread(runtime.queue_set_on_error, str(body.get("value") or ""), by)
                msg, ok = "ok", True
            except ValueError as e:
                msg, ok = str(e), False
        elif op == "save":   # {name, items?}: every item, or those named
            msg = await side_thread(runtime.queue_save, str(body.get("name") or ""), body.get("items"))
            ok = msg.startswith("saved")
        elif op == "load":
            msg = await side_thread(persons, runtime.queue_load, str(body.get("name") or ""), by)
            ok = msg.startswith("added")
        elif op == "rename":
            msg = await side_thread(runtime.queue_rename, body.get("name"), by)
            ok = not msg.startswith("not changed")
        elif op in ("skip", "duplicate"):
            msg = await side_thread(runtime.queue_change, op, item, None, by)
            ok = not msg.startswith("not changed")
        elif op == "params":   # a script's settings, or a step's wait and set values, checked as an edit is
            msg = await side_thread(persons, runtime.queue_params, item, body.get("params"), body.get("wait"),
                                          body.get("set"), by)
            ok = not msg.startswith("not changed")
        elif op == "ladder":   # one copy of the items per value, each checked as an add is
            msg = await side_thread(persons, runtime.queue_ladder, body.get("items"), body.get("key"),
                                          body.get("values"), by)
            ok = not msg.startswith("not added")
        else:
            return error(400, "unknown queue operation %r" % op)
        return await answered(msg, ok)

    def client_tools() -> List[str]:
        """The lab's tools a person's own Python may call (labharness.client): Kelvin's lookups that change nothing
        (read-only), read no web page and no text that would steer Kelvin (the lab's files, a script's output), as an
        agent over MCP calls them. What changes the lab goes through the person's own endpoints (the queue's run, add,
        start), so it is theirs, with their cards in the portal."""
        from ..agent.server import STEERING
        from .agent import MCP_ONLY
        have = getattr(agent, "read_only", set())
        return sorted(n for n in have if n not in getattr(agent, "open_world", set()) and n not in STEERING
                      and n not in MCP_ONLY)

    async def tools_list(request: Request) -> Response:
        """GET: the tools the client API may call, each {name, description, schema}."""
        described = getattr(agent, "described", {})
        return JSONResponse({"tools": [dict({"name": n}, **described.get(n, {})) for n in client_tools()]})

    async def tool_call(request: Request) -> Response:
        """POST {args}: one of client_tools, as an agent over MCP calls it (the lab's shared work only): {ok, text,
        images: [base64 PNG]}; 403 for any other tool (one that changes the lab is the queue's run, add or start)."""
        name = request.path_params["name"]
        if name not in client_tools():
            return error(403, "%s isn't one of the client API's tools (GET /api/tools lists them): what changes the "
                              "lab goes through the queue (run, add, start), with its cards in the portal" % name)
        try:
            body = await request.json()
        except ValueError:
            body = {}
        args = body.get("args") if isinstance(body, dict) else None
        if args is not None and not isinstance(args, dict):
            return error(400, "args is a mapping of the tool's arguments")
        result = await agent._tool(name, args or {}, Viewer())
        texts = [c.text for c in result.content if getattr(c, "type", "") == "text"]
        images = [c.data for c in result.content if getattr(c, "type", "") == "image"]
        failed = bool(result.is_error)
        return JSONResponse({"ok": not failed, "text": "\n".join(texts), "images": images},
                            status_code=400 if failed else 200)

    ON_THIS_COMPUTER = "Your library and running a run again are on the Kelvin computer."

    def as_person(fn: Any, *args: Any) -> Any:
        """A person's queueing from the Runs panel, on the thread that does it: filed under no chat, never under the
        one whose call changes the lab meanwhile."""
        with runtime.attributed({}):
            return fn(*args)

    async def run_now(fn: Any, *args: Any, library: bool = False) -> Response:
        """A person's Run from the Runs panel, the scan editor or the Sequence's functions: at the front of the queue
        and started, its approval asked as the queue's. Answered with {queue, message} (and the library), or at once
        with 202 {later} while that card waits for a person (soon)."""
        async def run() -> Response:
            try:
                out = await asyncio.to_thread(as_person, fn, *args)
                if library:
                    out["library"] = await asyncio.to_thread(runtime.library_view)
                return JSONResponse(out)
            except KeyError as e:
                return error(404, e.args[0] if e.args else "nothing like that in the library")
            except ValueError as e:
                return error(400, str(e))
            except OSError as e:   # a run.h5 another program holds, a library that can't be kept: said, never a 500
                return error(500, "Kelvin couldn't do that: %s" % (getattr(e, "strerror", None) or e))
        return await soon(run())

    # the scan editor's checks, on threads of their own (a check never takes one of the server's shared threads,
    # which a Stop's work once waited for), and of an editor's checks still waiting, only its newest
    checks = ThreadPoolExecutor(max_workers=2, thread_name_prefix="kelvin-check")
    newest_check: Dict[str, int] = {}   # each editor's latest check asked for
    check_count = itertools.count(1)

    async def checked(editor: str, fn: Any, *args: Any) -> Any:
        """fn(*args), a scan editor's check, on the checks' threads, with this request's context. editor: the editor
        that asks (its own key; "" for none): a check it asked for before its newest, still waiting when its turn
        comes, is dropped (None)."""
        n = next(check_count)
        if editor:
            newest_check[editor] = n

        def work() -> Any:
            if editor and newest_check.get(editor) != n:
                return None   # the scan changed again meanwhile: only the newest is checked
            return fn(*args)
        try:
            return await asyncio.get_running_loop().run_in_executor(checks, contextvars.copy_context().run, work)
        finally:
            if editor and newest_check.get(editor) == n:
                del newest_check[editor]

    async def library(request: Request) -> Response:
        """The person's library of scans and scripts (scanlibrary.py), for the Runs panel. GET: {scripts, scans}, the
        latest used first. POST, a person's change on this computer (no phone, no agent tool): {op: import, path}
        → {entry, check, library}; {op: rename, id, name} and {op: remove, id} → {library}; {op: run, id, params?,
        args?, queue?, position?} → {queue, message}: at the front of the queue and started, pausing after it
        (answered once the queue's approval is, or at once with 202 {later} while its card waits: soon), with queue:
        true at its end, or with position at that place (1 = first), not started. The scan editor (scanedit.py): {op:
        parts, id?, item?} → {id, name, edited_from, parts, lab, check}, a scan as its parts (a new one without id;
        item: a scan waiting in the queue, then also {item, library}); {op: check, parts, editor?} → its check
        (points, time, problems, its plan's text), or {superseded: true} when the same editor asked for a newer one
        meanwhile; {op: text, parts} → {text}: its plan's text, nothing kept (Save puts it back into the queue item
        with /api/queue op edit); {op: save, parts, from?} → {entry, new, library}, an entry of its own; {op: run, parts, from?, queue?} → {queue, message,
        entry, library}: saved, then run as above. The Sequence's functions: {op: meta, id, name?, color?,
        note?} → {entry, library} (a colour is #rrggbb, "" for none); {op: files} → {folders, files: [{path, rel, name,
        kind, folder}], more, folder}, the scripts in the lab's scripts folders (folder: the first, null when none is
        set); {op: inspect, path} → {name, path, settable, notes, problem}, a script read (never run)."""
        if role_of(request) != "owner":   # remote.py lists none of it either
            return error(403, ON_THIS_COMPUTER)
        if request.method == "GET":
            try:
                return JSONResponse(await asyncio.to_thread(runtime.library_view))
            except OSError as e:
                return error(500, str(e))
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return error(400, "send {op, ...}")
        op, by = str(body.get("op") or ""), person(request)
        entry_id = str(body.get("id") or "")
        base = str(body.get("from") or "") or None   # the scan an edited one came from
        try:
            if op == "import":
                out = await asyncio.to_thread(runtime.library_import, body.get("path"), by)
            elif op in ("rename", "remove"):
                await asyncio.to_thread(runtime.library_change, op, entry_id, body.get("name"), by)
                out = {}
            elif op == "run" and body.get("parts") is not None:   # from the scan editor: kept, then run
                return await run_now(runtime.scan_run, body["parts"], base, bool(body.get("queue")), by,
                                     library=True)
            elif op == "run":
                at = body.get("position")   # the Runs panel's ⇒: after the queue item the person selected
                if at is not None and (isinstance(at, bool) or not isinstance(at, int) or at < 1):
                    return error(400, "position is a place in the queue: 1 for the first")
                return await run_now(runtime.library_run, entry_id, body.get("params"), body.get("args"),
                                     bool(body.get("queue")), by, at)
            elif op == "parts":
                return JSONResponse(await checked("", runtime.scan_parts, entry_id or None, body.get("item")))
            elif op == "check":
                check = await checked(str(body.get("editor") or "")[:80], runtime.scan_check, body.get("parts"))
                return JSONResponse(check if check is not None else {"superseded": True})
            elif op == "text":
                return JSONResponse({"text": runtime.scan_text(body.get("parts"))})
            elif op == "save":   # Save: in the scan's place; Save as… (as_new): a scan of its own beside it
                out = await asyncio.to_thread(runtime.scan_save, body.get("parts"), base, by, bool(body.get("as_new")))
            elif op == "meta":   # a function's name, colour and note, each only when given
                out = {"entry": await asyncio.to_thread(runtime.library_meta, entry_id, body.get("name"),
                                                        body.get("color"), body.get("note"), by)}
            elif op == "files":   # read only: the list a new function is picked from
                return JSONResponse(await asyncio.to_thread(runtime.library_files))
            elif op == "inspect":   # read only, never run or imported
                return JSONResponse(await asyncio.to_thread(runtime.library_inspect, body.get("path")))
            else:
                return error(400, "unknown library operation %r (import, rename, remove, run, parts, check, text, "
                                  "save, meta, files or inspect)" % op)
        except KeyError as e:
            return error(404, e.args[0] if e.args else "nothing like that in the library")
        except ValueError as e:
            return error(400, str(e))
        except OSError as e:
            return error(500, "Kelvin could not keep the library: %s" % e)
        out["library"] = await asyncio.to_thread(runtime.library_view)
        return JSONResponse(out)

    # ---------------------------------------------------------------- the lab's experiments, from its VIs (Plan 4)

    def who(request: Request) -> str:
        """Who acts in the portal, by their account when one is signed in: who kept or approved a version."""
        return "%s (portal)" % runtime.user if runtime.user else person(request)

    def experiments_refused(request: Request, what: str = "") -> Optional[Response]:
        """The lab's experiments are seen and changed only on this computer (as the library); a trainee doesn't keep
        or approve one."""
        if role_of(request) != "owner":
            return error(403, ON_THIS_COMPUTER)
        if what:
            try:
                runtime.not_for_trainees(what)
            except PermissionError as e:
                return error(403, str(e))
        return None

    async def runs_live(request: Request) -> Response:
        """POST {name, value}: change a live input of the experiment running now, as the chat's set_live does, never
        waiting for the lab; a value that moves a drive still passes the gate when the experiment applies it.
        {said}, or 400 with Kelvin's words (no run, no such input, a value it doesn't take)."""
        refused = experiments_refused(request)
        if refused is not None:
            return refused
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not str(body.get("name") or "").strip():
            return error(400, "send {name, value}: the live input and its new value")
        changed, said = await asyncio.to_thread(runtime.set_live_result, str(body["name"]), body.get("value"), "",
                                                who(request))
        if not changed:
            return error(400, said)
        return JSONResponse({"said": said})

    async def experiments_list(request: Request) -> Response:
        """GET: the lab's experiments (each with its latest version, standing, actions and live inputs) and the
        drafts nobody kept yet."""
        refused = experiments_refused(request)
        if refused is not None:
            return refused
        return JSONResponse(await asyncio.to_thread(runtime.experiments_data))

    async def experiment_view(request: Request) -> Response:
        """GET ?version=N: one of the lab's experiments, its versions, and one version's code, diff and checks."""
        refused = experiments_refused(request)
        if refused is not None:
            return refused
        raw = request.query_params.get("version")
        try:
            version = int(raw) if raw else None
        except ValueError:
            return error(400, "version is a version's number")
        try:
            return JSONResponse(await asyncio.to_thread(runtime.experiment_data, request.path_params["name"],
                                                        version))
        except KeyError as e:
            return error(404, e.args[0] if e.args else str(e))

    async def experiment_draft(request: Request) -> Response:
        """GET: a draft as the review shows it. DELETE: the person lets it go, deleted (a trainee doesn't)."""
        refused = experiments_refused(request, "let a translation go" if request.method == "DELETE" else "")
        if refused is not None:
            return refused
        try:
            if request.method == "DELETE":
                await asyncio.to_thread(as_person, runtime.let_draft_go, request.path_params["draft"], who(request))
                return JSONResponse({"ok": True})
            return JSONResponse(await asyncio.to_thread(runtime.draft_data, request.path_params["draft"]))
        except KeyError as e:
            return error(404, e.args[0] if e.args else str(e))
        except ValueError as e:
            return error(400, str(e))

    async def experiment_translate(request: Request) -> Response:
        """POST {path, name}: a VI translated by the person's model, checked and rehearsed on the simulated lab, as a
        draft to review (it takes minutes). One at a time, on the thread LabVIEW reads go on (409 meanwhile)."""
        refused = experiments_refused(request, "translate a VI into one of the lab's experiments")
        if refused is not None:
            return refused
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not str(body.get("path") or "").strip():
            return error(400, "send {path}: the VI to translate")
        path = str(body["path"]).strip()
        try:
            out = await asyncio.wrap_future(runtime.labview_reads.submit(
                as_person, runtime.translate_vi_data, path, str(body.get("name") or ""),
                doing=runtime.translating(path)))
        except Underway as e:
            return error(409, str(e))
        except (OSError, ValueError) as e:
            return error(400, str(e))
        return JSONResponse(out)

    async def experiment_keep(request: Request) -> Response:
        """POST {draft, name, new_version}: the person keeps a draft they read in the portal: version 1, approved by
        them (under a name kept already, only with new_version: its next version). Refused while anything blocks."""
        refused = experiments_refused(request, "keep one of the lab's experiments")
        if refused is not None:
            return refused
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not body.get("draft"):
            return error(400, "send {draft, name}")
        try:
            out = await asyncio.to_thread(as_person, runtime.keep_experiment_as, str(body["draft"]),
                                          str(body.get("name") or ""), who(request), bool(body.get("new_version")))
        except KeptAlready as e:   # what the next version would be, and what changed, for the person to read first
            return JSONResponse({"error": str(e), "version": e.version, "diff": e.diff}, status_code=409)
        except FileExistsError as e:
            return error(409, str(e))
        except ValueError as e:
            return error(400, str(e))
        return JSONResponse(out)

    async def experiment_approve(request: Request) -> Response:
        """POST {version}: the person approves a version of one of the lab's experiments, having read what changed."""
        refused = experiments_refused(request, "approve a version of one of the lab's experiments")
        if refused is not None:
            return refused
        try:
            body = await request.json()
        except ValueError:
            body = None
        try:
            version = int((body or {}).get("version"))
        except (TypeError, ValueError):
            return error(400, "send {version}: the version's number")
        try:
            return JSONResponse(await asyncio.to_thread(as_person, runtime.approve_experiment,
                                                        request.path_params["name"], version, who(request)))
        except KeyError as e:
            return error(404, e.args[0] if e.args else str(e))
        except ValueError as e:
            return error(400, str(e))

    async def experiment_run(request: Request) -> Response:
        """POST {action, params, queue}: run one of the lab's experiments' actions, first in the queue (or last, with
        queue), as a script item; its approval comes as the queue's, as for the library's scripts. {queue, message}."""
        refused = experiments_refused(request)
        if refused is not None:
            return refused
        name = request.path_params["name"]
        if not runtime.experiments.has(name):
            return error(404, "the lab has no experiment %r" % name)
        try:
            body = await request.json()
        except ValueError:
            body = {}
        body = body if isinstance(body, dict) else {}
        item = {"script": name}
        if body.get("action"):
            item["action"] = str(body["action"])
        if isinstance(body.get("params"), dict) and body["params"]:
            item["params"] = body["params"]
        return await run_now(runtime.queue_run_now, [json.dumps(item)], bool(body.get("queue")), person(request))

    async def labview_scans(request: Request) -> Response:
        """POST {folder, vis: [the VIs' paths], instruments: [{address, name, card}]}: measurement VIs a person chose in
        Set up, translated into scans and kept in their library (Runs → Scans) as LabVIEW's, with the instruments
        named as in the review. On this computer only, as the library is. {kept, not, library}. The folder is read
        again as Set up reads it: one at a time, on the thread kept for that (409 meanwhile)."""
        if role_of(request) != "owner":
            return error(403, ON_THIS_COMPUTER)
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not str(body.get("folder") or "").strip():
            return error(400, "send {folder, vis, instruments}")
        vis = [str(v) for v in body.get("vis") or [] if isinstance(v, str)]
        if not vis:
            return error(400, "Choose the VIs to keep as scans.")
        chosen = [c for c in body.get("instruments") or [] if isinstance(c, dict)]
        try:
            out = await asyncio.wrap_future(runtime.labview_reads.submit(
                as_person, runtime.labview_scans, str(body["folder"]).strip(), vis, chosen, person(request)))
        except Underway as e:
            return error(409, str(e))
        except (OSError, ValueError) as e:
            return error(400, str(e))
        out["library"] = await asyncio.to_thread(runtime.library_view)
        return JSONResponse(out)

    def sm_why(e: Exception) -> str:
        return str(e).splitlines()[0][:200] if str(e) else type(e).__name__

    async def specialmeasure_view(request: Request) -> Response:
        """The lab's Special Measure, read (no MATLAB is run, MATLAB isn't needed) to switch the lab to Kelvin as its
        rack has it: {folder, setup?: the setup script to start from}. Each instrument of the rack with its likely card,
        its channels' names, limits and ramp rates, who answers at its address now (asked as a scan asks); the scans
        found, translated. One folder at a time, on the thread kept for reading the lab's programs (409 meanwhile)."""
        problem = busy_problem(setup_too=True)
        if problem:
            return error(409, problem)
        body = await request.json()
        folder = str(body.get("folder") or "").strip()
        if not folder:
            return error(400, "Choose the folder with your Special Measure (its setup scripts, sm and its scans).")
        setup = str(body.get("setup") or "").strip() or None
        try:
            return JSONResponse(await asyncio.wrap_future(runtime.labview_reads.submit(
                runtime.specialmeasure_found, folder, setup)))
        except Underway as e:
            return error(409, str(e))
        except (OSError, ValueError) as e:
            return error(400, str(e))
        except Exception as e:   # nothing was changed: say what went wrong rather than a bare 500
            return error(500, "Kelvin could not read that Special Measure folder (%s)" % sm_why(e))

    async def specialmeasure_scans(request: Request) -> Response:
        """POST {folder, setup, scans: [{path, index}], instruments: [{rack, name, card}]}: Special Measure scans a
        person chose in Set up, translated with the instruments named as in the review and kept in their library
        (Runs → Scans) as Special Measure's. On this computer only, as the library is. {kept, not, library}."""
        if role_of(request) != "owner":
            return error(403, ON_THIS_COMPUTER)
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not str(body.get("folder") or "").strip():
            return error(400, "send {folder, setup, scans, instruments}")
        scans = [s for s in body.get("scans") or [] if isinstance(s, dict) and isinstance(s.get("path"), str)]
        if not scans:
            return error(400, "Choose the scans to keep.")
        chosen = [c for c in body.get("instruments") or [] if isinstance(c, dict)]
        try:
            out = await asyncio.wrap_future(runtime.labview_reads.submit(
                as_person, runtime.specialmeasure_scans, str(body["folder"]).strip(),
                str(body.get("setup") or "").strip() or None, scans, chosen, person(request)))
        except Underway as e:
            return error(409, str(e))
        except (OSError, ValueError) as e:
            return error(400, str(e))
        except Exception as e:
            return error(500, "Kelvin could not keep those scans (%s)" % sm_why(e))
        out["library"] = await asyncio.to_thread(runtime.library_view)
        return JSONResponse(out)

    async def specialmeasure_runs(request: Request) -> Response:
        """POST {folder, runs: [folders, as the survey lists them]}: Special Measure's run files (NNN_name.mat) in
        those folders imported as runs, each its own, with its number, name, comments and when it was taken; one
        imported already is left. {imported, left, failed: [{file, why}], more}: at most MAX_SM_IMPORT at a time."""
        if role_of(request) != "owner":
            return error(403, ON_THIS_COMPUTER)
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not str(body.get("folder") or "").strip():
            return error(400, "send {folder, runs}")
        runs = [str(r) for r in body.get("runs") or [] if isinstance(r, str)]
        if not runs:
            return error(400, "Choose the folders of runs to import.")
        try:
            return JSONResponse(await asyncio.to_thread(as_person, runtime.import_sm_runs,
                                                        str(body["folder"]).strip(), runs, person(request)))
        except (OSError, ValueError) as e:
            return error(400, str(e))
        except Exception as e:
            return error(500, "Kelvin could not import those runs (%s)" % sm_why(e))

    async def run_again(request: Request) -> Response:
        """A run again, from the Runs panel; on this computer only. GET: {kind, name, text? (a plan's), script? ({path,
        exists, changed, sha256, params, args, python}), conditions ([{key, then, now, unit, differs, settable,
        drive}]: its start beside the lab read now), differ, read_now}. POST {restore, version?: then | now, queue?}
        → {queue, message}: the same plan, or the same script with its values (then: as that run ran it), with the
        settings restored that differ now if asked; at the front of the queue and started, pausing after it, or with
        queue: true at its end."""
        if role_of(request) != "owner":   # remote.py lists none of it either
            return error(403, ON_THIS_COMPUTER)
        run_id = request.path_params["run_id"]
        try:
            if request.method == "GET":
                return JSONResponse(await asyncio.to_thread(runtime.run_again_view, run_id))
            try:
                body = await request.json()
            except ValueError:
                body = {}
            body = body if isinstance(body, dict) else {}
            return await run_now(runtime.run_again, run_id, bool(body.get("restore")),
                                 str(body.get("version") or "then"), bool(body.get("queue")), person(request))
        except KeyError as e:
            return error(404, e.args[0] if e.args else "no such run")
        except ValueError as e:
            return error(400, str(e))
        except OSError as e:   # a run.h5 another program holds, or one that can't be read: said, never a bare 500
            return error(500, "Kelvin couldn't read run %s: %s" % (run_id, getattr(e, "strerror", None) or e))

    routes = [
        Route("/", index),
        Route("/api/me", me),
        Route("/api/me/forget", forget_me, methods=["POST"]),
        Route("/api/phone", phone, methods=["GET", "POST"]),
        Route("/api/phone/firewall", phone_firewall, methods=["POST"]),
        Route("/api/phone/direct", phone_direct, methods=["POST", "DELETE"]),
        Route("/auth/callback", auth_callback),
        Route("/api/chatgpt", chatgpt_view),
        Route("/api/chatgpt/signin", chatgpt_signin, methods=["POST"]),
        Route("/api/chatgpt/signout", chatgpt_signout, methods=["POST"]),
        Route("/api/chatgpt/welcomed", chatgpt_welcomed, methods=["POST"]),
        Route("/api/hub", hub_view),
        Route("/api/hub/sync", hub_sync, methods=["POST"]),
        Route("/api/hub/terms", hub_terms, methods=["POST"]),
        Route("/api/services", services_view, methods=["GET", "POST"]),
        Route("/api/services/{service_id}", service_view, methods=["DELETE", "PATCH"]),
        Route("/api/services/{service_id}/test", service_test, methods=["POST"]),
        Route("/api/cards", cards_view, methods=["GET", "POST"]),
        Route("/api/cards/check", card_check, methods=["POST"]),
        Route("/api/cards/status", card_status, methods=["POST"]),
        Route("/api/cards/delete", card_delete, methods=["POST"]),
        Route("/api/cards/draft", card_draft, methods=["POST"]),
        Route("/api/cards/try", card_try, methods=["POST"]),
        Route("/api/cards/contribute", card_contribute, methods=["POST"]),
        Route("/api/devices/{device_id}", device, methods=["DELETE"]),
        Route("/api/bootstrap", bootstrap),
        Route("/api/session", session_view, methods=["GET", "POST", "DELETE"]),
        Route("/api/accounts", accounts_view, methods=["POST"]),
        Route("/api/accounts/remove", accounts_remove, methods=["POST"]),
        Route("/api/session/reset", session_reset, methods=["POST"]),
        Route("/api/session/hub", session_hub, methods=["POST"]),
        Route("/api/account/rekey", account_rekey, methods=["POST"]),
        Route("/api/account", account_view, methods=["POST", "DELETE"]),
        Route("/api/lab-log", lab_log),
        Route("/api/claude-code", claude_code_view),
        Route("/api/update", update_view, methods=["GET", "POST"]),
        Route("/api/collection", collection_view, methods=["GET", "POST"]),
        Route("/api/chats", chats, methods=["GET", "POST"]),
        Route("/api/chats/{chat_id}", chat, methods=["GET", "PATCH", "DELETE"]),
        Route("/api/chats/{chat_id}/turn", turn, methods=["POST"]),
        Route("/api/chats/{chat_id}/steer", steer, methods=["POST"]),
        Route("/api/chats/{chat_id}/compare", compare, methods=["POST"]),
        Route("/api/chats/{chat_id}/choose", choose, methods=["POST"]),
        Route("/api/chats/{chat_id}/review", second_opinion, methods=["POST"]),
        Route("/api/projects", projects, methods=["GET", "POST"]),
        Route("/api/projects/{project_id}", project, methods=["GET", "PATCH", "DELETE"]),
        Route("/api/projects/{project_id}/notes/{note_id}", note, methods=["DELETE"]),
        Route("/api/projects/{project_id}/papers/{paper_id}", paper, methods=["DELETE"]),
        Route("/api/projects/{project_id}/devices", devices_view, methods=["GET", "POST"]),
        Route("/api/projects/{project_id}/devices/{device_id}", device_view, methods=["PATCH"]),
        Route("/api/projects/{project_id}/summary", summary_view, methods=["PUT", "POST"]),
        Route("/api/mount", mount_view, methods=["GET", "POST"]),
        Route("/api/protection", protection_view),
        Route("/api/hands", hands_view, methods=["POST"]),
        Route("/api/owner/ask", ask_owner, methods=["POST"]),
        Route("/api/memory", memory_view),
        Route("/api/memory/notes/{note_id}", memory_note, methods=["DELETE"]),
        Route("/api/know", know_view),
        Route("/api/know/menu", know_menu),
        Route("/api/know/{kind}/{scope}/{name}", know_item, methods=["DELETE", "POST"]),
        Route("/api/skills/import", skill_import, methods=["POST"]),
        Route("/api/skills/export/{scope}/{name}", skill_export),
        Route("/api/stop", stop, methods=["POST"]),
        Route("/api/approvals/{request_id}", approval, methods=["POST"]),
        Route("/api/approvals/{request_id}/ask", confirm_ask, methods=["POST"]),
        Route("/api/incident", incident, methods=["POST"]),
        Route("/api/safe", safe_view, methods=["POST"]),
        Route("/api/owner-pin", owner_pin, methods=["GET", "POST"]),
        Route("/api/state", state),
        Route("/api/mode", approval_mode, methods=["GET", "POST"]),
        Route("/api/lab", lab_view, methods=["GET", "POST"]),
        Route("/api/lab/install", lab_install, methods=["POST"]),
        Route("/api/environments", environments_view, methods=["GET", "POST"]),
        Route("/api/chats/{chat_id}/wake", wake_view, methods=["DELETE"]),
        Route("/api/chats/{chat_id}/media/{name}", media, methods=["GET"]),
        Route("/api/chats/{chat_id}/attachments", attachments, methods=["POST"]),
        Route("/api/reports", reports_view, methods=["GET", "POST"]),
        Route("/api/reports/tree", reports_tree),
        Route("/api/reports/refresh", reports_refresh, methods=["POST"]),
        Route("/api/reports/open-folder", reports_open_folder, methods=["POST"]),
        Route("/api/reports/{name:path}/open", report_open, methods=["POST"]),
        Route("/api/reports/{name:path}", report_file),
        Route("/api/watches", watches_view, methods=["GET", "POST"]),
        Route("/api/watches/{watch_id}", watch_view, methods=["DELETE"]),
        Route("/api/alarms/{alarm_id}/ack", alarm_ack, methods=["POST"]),
        Route("/api/lab-memory", lab_memory_view, methods=["GET", "POST"]),
        Route("/api/lab-memory/{note_id}", lab_memory_note, methods=["POST", "DELETE"]),
        Route("/api/team", team_view, methods=["GET", "POST"]),
        Route("/api/notebook", notebook_view, methods=["GET", "POST"]),
        Route("/api/samples/pictures", sample_pictures, methods=["GET", "POST"]),
        Route("/api/samples/picture", sample_picture, methods=["GET"]),
        Route("/api/notebook/sign", notebook_sign, methods=["POST"]),
        Route("/api/notebook/draft", notebook_draft, methods=["POST"]),
        Route("/api/analysis", analysis_view, methods=["POST"]),
        Route("/api/analysis/columns", analysis_columns),
        Route("/api/analysis/auto", analysis_auto, methods=["POST"]),
        Route("/api/analysis/keep", analysis_keep, methods=["POST"]),
        Route("/api/analysis/csv", analysis_csv, methods=["POST"]),
        Route("/api/notify/test", notify_test, methods=["POST"]),
        Route("/api/instruments/scan", scan_view, methods=["POST"]),
        Route("/api/instruments/scripts", scripts_view, methods=["POST"]),
        Route("/api/instruments/scripts-folder", scripts_folder, methods=["GET", "POST"]),
        Route("/api/instruments/labview", labview_view, methods=["POST"]),
        Route("/api/instruments/labview/scans", labview_scans, methods=["POST"]),
        Route("/api/instruments/specialmeasure", specialmeasure_view, methods=["POST"]),
        Route("/api/instruments/specialmeasure/scans", specialmeasure_scans, methods=["POST"]),
        Route("/api/instruments/specialmeasure/runs", specialmeasure_runs, methods=["POST"]),
        Route("/api/labview/translate", experiment_translate, methods=["POST"]),
        Route("/api/experiments", experiments_list),
        Route("/api/experiments/keep", experiment_keep, methods=["POST"]),
        Route("/api/experiments/drafts/{draft}", experiment_draft, methods=["GET", "DELETE"]),
        Route("/api/experiments/{name}", experiment_view),
        Route("/api/experiments/{name}/approve", experiment_approve, methods=["POST"]),
        Route("/api/experiments/{name}/run", experiment_run, methods=["POST"]),
        Route("/api/instruments/{name}/limits", instrument_limits, methods=["GET", "POST"]),
        Route("/api/instruments/setup", setup_view, methods=["GET", "POST"]),
        WebSocketRoute("/api/shell", shell_socket),   # the Terminal's shells: this computer's own page only
        Route("/api/data-folder", data_folder, methods=["GET", "POST"]),
        Route("/api/backup", backup_view, methods=["POST"]),
        Route("/api/folder", folder_view, methods=["GET", "POST"]),
        Route("/api/browse", browse_view),
        Route("/api/instruments/{name}/manual", instrument_manual, methods=["POST", "PUT"]),
        Route("/api/instruments/{name}/open", instrument_open, methods=["POST"]),
        Route("/api/instruments/{name}/switch", instrument_switch, methods=["POST"]),
        Route("/api/instruments/{name}/rename", instrument_rename, methods=["POST"]),
        Route("/api/instruments/draft", draft_view, methods=["POST"]),
        Route("/api/instruments/card", card_for_found, methods=["POST"]),
        Route("/api/settings", settings_view, methods=["GET", "POST"]),
        Route("/api/quit", quit_app, methods=["POST"]),
        Route("/api/app/show", show_app, methods=["POST"]),
        Route("/api/bus/clear", bus_clear, methods=["POST"]),
        Route("/api/live", live),
        Route("/api/runs", runs),
        Route("/api/runs/stop", stop_run, methods=["POST"]),
        Route("/api/runs/live", runs_live, methods=["POST"]),
        Route("/api/queue", queue, methods=["GET", "POST"]),
        Route("/api/tools", tools_list),                                  # the client API's lookups (client.py)
        Route("/api/tools/{name}", tool_call, methods=["POST"]),
        Route("/api/later/{job}", later_view),
        Route("/api/home", home_view, methods=["GET", "POST"]),
        Route("/api/home/blocks/{block_id}", home_block, methods=["POST", "DELETE"]),
        Route("/api/library", library, methods=["GET", "POST"]),
        Route("/api/runs/{run_id}/again", run_again, methods=["GET", "POST"]),
        Route("/api/runs/{run_id}", run_data),
        Route("/api/runs/{run_id}/open", run_open, methods=["POST"]),
        Route("/api/runs/{run_id}/files/{name}", run_file),
        Route("/api/runs/{run_id}/files/{name}/open", run_open, methods=["POST"]),
        Route("/api/runs/{run_id}/export", run_export),
        Route("/static/{name}", static),
        Route("/static/vendor/xterm/{name}", vendor),
        # Help and the first-run checklist, ELN records, calibration, cards in the reader's language (labops.py)
        *labops.routes(runtime, settings, home, lambda request: runtime.user or person(request),
                       lambda request: chat_viewer(request.query_params.get("chat"), person=True)),
    ]
    from . import governance   # the config history (audit view, rollback), the lab's roles, the owner's notices
    routes += governance.routes(runtime, settings, accounts, needs_owner, lab_post, person, configure_notifications,
                                busy_problem)
    app = Starlette(routes=routes, lifespan=lifespan)
    app.state.agent = agent
    app.state.remote = remote
    app.state.shells = shells
    app.state.signin = signin
    app.state.hub = hub
    app.state.setup = setup
    if accounts is not None:   # one person without a password goes straight in; otherwise the sign-in screen
        runtime.shared_log = home / "instrument-log.jsonl"
        listed = accounts.list()
        if len(listed) == 1 and not listed[0]["password"]:
            sign_in(accounts.find(listed[0]["name"]), "")
        else:
            settings.use(None)
            signin.use(nobody)
            runtime.use_user(None, nobody)
            if providers is None:
                agent.providers = make_providers(settings, signin)
    else:   # one person, as before accounts
        hub.use(home)
    def paired_with(token: str) -> Optional[str]:
        """Whose phone this token is, among everyone with an account (each person's phones are their own)."""
        from .remote import token_hash
        h = token_hash(token) if token else ""
        for a in accounts.list() if accounts is not None and h else []:
            try:
                mine = json.loads(accounts.settings_path(accounts.find(a["name"])).read_text(encoding="utf-8"))
            except (OSError, ValueError, KeyError):
                continue
            if any(isinstance(d, dict) and hmac.compare_digest(str(d.get("hash") or ""), h) for d in mine.get("devices") or []):
                return a["name"]
        return None

    relay_app["app"] = app

    settings.client_key   # made now, so a person's own Python finds it in settings.json (labharness.client)
    guard = Guard(app, settings.access_key, hosts, remote,
                  signed_in=None if accounts is None else lambda: session["user"] is not None,
                  paired_with=None if accounts is None else paired_with,
                  operating=lambda: runtime.operating,
                  client=lambda: settings.client_key)   # labharness.client: CLIENT_PATHS only
    return guard


def update_summary(updater: Any, mode: str) -> Dict[str, Any]:
    from .. import updater as updates
    return updates.view(updater, mode)


def claude_code_enabled() -> bool:
    from .. import claudecode   # Claude Code bridge (temporary)
    return claudecode.enabled()


def suggested_name() -> str:
    """The computer's name for this person, offered when the first account is made."""
    import getpass
    try:
        return getpass.getuser()[:40]
    except Exception:
        return ""


def lab_data_folder(home: Path, lab: Any, info: Optional[Dict[str, Any]] = None, key: Optional[str] = None,
                    record: bool = True) -> Path:
    """The folder a lab keeps its data in when nobody chose one: its own, named after it (labfolders.py). info:
    the lab's open_home_lab info (its config file)."""
    from .. import labfolders
    where = (info or {}).get("path") or key
    return labfolders.folder_for(home, lab.config.name, str(Path(where).resolve()) if where else None,
                                 record=record)


def data_folder_for(settings: Settings, home: Path, default: Optional[Path] = None) -> Any:
    """The data folder the user chose in Settings, if Kelvin can write there now; otherwise the default, and why."""
    default = default or home / "lab"
    chosen = settings.get("data_dir")
    if not chosen:
        return default, None
    try:
        Path(chosen).mkdir(parents=True, exist_ok=True)
        probe = Path(chosen) / ".kelvin-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return Path(chosen), None
    except OSError as e:
        return default, ("Your data folder %s can't be written to now (%s), so Kelvin saves to %s until it can."
                         % (chosen, e.strerror or e, default))


def main(argv: Optional[List[str]] = None) -> None:
    import uvicorn

    ap = argparse.ArgumentParser(prog="python -m labharness.web", description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--data-dir", help="runs, the lab record and reports (default: the folder chosen in Settings, "
                                       "else the lab's own)")
    ap.add_argument("--settings", default=str(Path.home() / "Kelvin" / "settings.json"))
    ap.add_argument("--approval-timeout", type=float, default=300)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--no-setup", action="store_true", help="do not look for connected instruments on start")
    ap.add_argument("--no-accounts", action="store_true",
                    help="one person, no sign-in (also the case with --data-dir)")
    args = ap.parse_args(argv)

    settings = Settings(args.settings)
    home = Path(args.settings).parent
    # the person's lab.yaml next to the settings; none yet: a lab with no instruments until Set up finds them
    lab, envelope, info = open_home_lab(home, settings.switched_off,
                                        Collection(home) if settings.get("collection") != "off" else None,
                                        connect=False)   # connected once the portal is up
    accounts = None if (args.no_accounts or args.data_dir) else Accounts(home)   # people sign in (accounts.py)
    if accounts is not None:
        data_dir, problem = home / "lab", None   # until someone signs in
    else:   # a data folder chosen in Settings, else (or while it can't be written) the lab's own
        data_dir, problem = (Path(args.data_dir), None) if args.data_dir else data_folder_for(
            settings, home, lab_data_folder(home, lab, info))
    runtime = LabRuntime(lab, WebApprover(timeout=args.approval_timeout), data_dir, envelope)
    runtime.data_problem = problem
    if accounts is None and not args.data_dir:
        runtime.lab_folder = lambda new, about: None if settings.get("data_dir") else lab_data_folder(home, new, about)
    runtime.lab_info = info
    if accounts is not None:
        store = ChatStore(home / "lab" / "chats", create=False)
    else:
        store = ChatStore(Path(args.data_dir or home / "lab") / "chats")
    hosts = ("127.0.0.1:%d" % args.port, "localhost:%d" % args.port)
    app = create_app(runtime, settings, store, hosts=hosts, auto_setup=not args.no_setup,
                     accounts=accounts, sync_collection=True)
    url = "http://127.0.0.1:%d/#%s" % (args.port, settings.access_key)
    print("Kelvin portal: %s" % url, file=sys.stderr, flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
