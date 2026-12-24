"""Portal settings: API keys, model choices and the user's global instructions, kept in local JSON files.

Keys are read by the server only and sent nowhere except their own provider;
the browser can see whether a key is configured, never its value.

With accounts (accounts.py) there are two files: the computer's (~/Kelvin/settings.json: which lab, setting up
instruments, phone access, the portal's access key) and the signed-in person's (~/Kelvin/users/<name>/settings.json:
everything else). A person with a password has their keys encrypted with it. Without accounts both are one file.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .store import IN_USE_TRIES, MAX_INSTRUCTIONS

ENV = {
    "anthropic_api_key": "ANTHROPIC_API_KEY",
    "openai_api_key": "OPENAI_API_KEY",
    "gemini_api_key": "GEMINI_API_KEY",
}
# a webhook or heartbeat URL is a credential too, and so is the email account's password
SECRET = set(ENV) | {"local_api_key", "webhook", "openalex_api_key", "smtp_password", "heartbeat"}
# secrets Kelvin keeps itself, never shown or set from the browser: the Kelvin account's token on the hub (central.py;
# sharing goes over it too, hubsync.py)
SEALED = SECRET | {"account_token"}   # encrypted with the password
GONE_HUB = ("hub_url", "hub_token", "hub_installations")   # Kelvin 0.3.9 to 0.3.12 connected to the hub on its own
EDITABLE = SECRET | {"local_base_url", "local_models", "default_model", "instructions", "learn", "notify_kinds",
                     "reviewer", "literature", "auto_setup", "manuals", "scan_network", "auto_cards", "auto_report",
                     "answer_words", "phone_relay", "ask_folder", "text_size", "card_language", "checklist",
                     "report_kinds", "claude_code", "claude_code_path",   # these two: Claude Code bridge
                     "updates", "hub_share", "hub_old_runs", "collection", "idle_off", "idle_off_all",
                     "smtp_host", "smtp_port", "smtp_security", "smtp_user", "smtp_from", "smtp_to",   # email notices
                     "heartbeat_minutes", "approval_wait", "lab_scripts_python",
                     "sequence_react",   # Kelvin answers a stop or a failure of the sequence at once (notices.py)
                     "compare_models",   # Compare under the message box (Settings -> Models): off unless on
                     "thinking",   # how hard the model thinks (Settings -> Models -> Thinking): one of THINKING
                     "wakes_per_day"}    # how often a chat may be continued by itself in 24 hours (wakeups.py)
# the computer's, shared by everyone who uses it; the rest is each person's own
LAB = {"access_key", "client_key", "auto_setup", "manuals", "scan_network", "auto_cards", "phone", "phone_port",
       "updates", "account_hub", "hub_installation", "instruments_off", "hands_on", "lab_scripts", "collection",
       "idle_off", "idle_off_all", "approval_wait", "lab_scripts_python"}

ANSWER_WORDS = 200   # the default word budget for answers (brevity.py)
# How hard the model thinks (providers/base.EFFORT): Standard (medium) answers sooner and costs less, Deep (high, the
# default) is for a lab's multi-step work, Deepest (xhigh) for hard problems, Maximum (max) thinks longest of all, for
# the hardest (GPT, which has no max, gets xhigh). A message that asks Kelvin to think hard gets at least xhigh for its
# turn (agent.py).
THINKING = ("medium", "high", "xhigh", "max")
DEFAULT_THINKING = "high"
IDLE_OFF_MINUTES = 60   # outputs left on this long with nothing happening go to safe (LabRuntime._idle_check)
APPROVAL_WAIT_MINUTES = 60   # a request nobody answered at the computer waits this long for the phone, then declines
HEARTBEAT_MINUTES = 5        # minutes between heartbeat pings
MAX_RECENT_FOLDERS = 8   # chats' folders the folder menu offers again
TEXT_SIZES = (0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0)   # the desktop window's zoom, each person's own
CARD_LANGUAGES = ("zh-Hans",)   # approval cards shown in another language (cardlang.py); "" is English, as written

# The model a chat starts with when nobody chose one under Settings → Models → Default model for new chats: Claude
# Opus, through a Claude API key, else through the Claude Code on this computer (the owner's choice, 2026-10-29).
# Settings says which model Automatic is, since F3 #25 found it silently Opus; a person who wants another picks it there.
DEFAULT_MODELS = ("anthropic:claude-opus-5-5", "hub-anthropic:claude-opus-5-5", "claudecode:opus")
# Claude's models named without their service, as Claude Code takes them ("sonnet") or by their id alone
# ("claude-sonnet-5-5"): F3 #25 found "claudecode:sonnet" needed in some places while "sonnet" worked in others
CLAUDE = {"sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5", "haiku": "claude-haiku-5-5",
          "fable": "claude-fable-5-1"}
BRIDGE = {"claude-sonnet-5-5": "sonnet", "claude-opus-5-5": "opus", "claude-haiku-5-5": "haiku"}   # Claude Code's


def _own_keys() -> bool:
    from ..edition import own_keys
    return own_keys()


def default_model(keys: List[str], chosen: Optional[str] = "") -> Optional[str]:
    """The model a new chat starts with, of the keys the services offer now: the one chosen in Settings while it is
    offered, else Claude Opus (DEFAULT_MODELS), else the first one (None: none)."""
    if chosen and chosen in keys:
        return chosen
    for key in DEFAULT_MODELS:
        if key in keys:
            return key
    return (list(keys) or [None])[0]


def resolve_model(key: str, available: Any) -> str:
    """A model key as the services know it ("anthropic:claude-sonnet-5-5"), from one written as people and Claude Code
    write it: "sonnet", "claude-sonnet-5-5", "anthropic:sonnet", "claudecode:claude-sonnet-5-5". A bare Claude model
    goes to the Claude API key when there is one, else through the Kelvin hub, else to Claude Code.
    available(service): is it set up here? Anything else comes back as it was (the caller says why it can't be
    used)."""
    text = str(key or "").strip()
    service, colon, model = text.partition(":")
    if not colon:   # no service named: a Claude model's name or id alone
        model, service = text, ""
    low = model.lower()
    full = CLAUDE.get(low, low if low in CLAUDE.values() else "")
    if not full:
        return text
    if service == "anthropic" or (not service and available("anthropic")):
        return "anthropic:" + full
    if service == "hub-anthropic" or (not service and available("hub-anthropic")):   # through the Kelvin hub
        return "hub-anthropic:" + full
    if (service == "claudecode" or not service) and full in BRIDGE and (service or available("claudecode")):
        return "claudecode:" + BRIDGE[full]
    return text


def bridge_alias(model_key: str) -> str:
    """The Claude Code model for a job Claude Code does for a chat (operate_computer): the chat's own Claude model,
    else the default's, Opus."""
    service, _, model = str(model_key or "").partition(":")
    default = BRIDGE[DEFAULT_MODELS[0].partition(":")[2]]
    if service == "claudecode" and model:
        return model
    if service == "anthropic":
        return BRIDGE.get(model, default)
    return default


def _text_size(value: str) -> str:
    """What is stored for the text size: the nearest of TEXT_SIZES as a factor ("" for 100%)."""
    try:
        size = min(TEXT_SIZES, key=lambda s: abs(s - float(value)))
    except ValueError:
        return ""
    return "" if size == 1.0 else "%g" % size


def _answer_words(value: str) -> str:
    """What is stored for the answer length: "off", or a number of words from 50 to 2000 ("" for the default)."""
    if value.lower() in ("off", "0", "no", "false", "any"):
        return "off"
    try:
        n = max(50, min(2000, int(float(value))))
    except (ValueError, OverflowError):   # 1e999, inf: no number
        return ""
    return "" if n == ANSWER_WORDS else str(n)


def _idle_off(value: str) -> str:
    """What is stored for the idle switch-off: "off", or minutes from 5 to 1440 ("" for the default)."""
    if value.lower() in ("off", "0", "no", "false", "never"):
        return "off"
    try:
        n = max(5, min(1440, int(float(value))))
    except (ValueError, OverflowError):   # 1e999, inf: no number
        return ""
    return "" if n == IDLE_OFF_MINUTES else str(n)


def _minutes(value: str, low: int, high: int, default: int, off: bool = False) -> str:
    """What is stored for a number of minutes: "off" (where allowed), or minutes from low to high ("" for the
    default)."""
    if off and value.lower() in ("off", "0", "no", "false", "never"):
        return "off"
    try:
        n = max(low, min(high, int(float(value))))
    except (ValueError, OverflowError):   # 1e999, inf: no number
        return ""
    return "" if n == default else str(n)


def _load(path: Optional[Path]) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------------ the lab's scripts folders

def _folder_text(folder: Any) -> str:
    """A folder as a person gave it, without the spaces and quotes around it (Windows' Copy as path adds quotes)."""
    return str(folder or "").strip().strip('"').strip()


def _folder_key(folder: str) -> Path:
    """A folder as the lab's scripts folders are compared: its full path, links and junctions followed (Windows
    compares without case)."""
    try:
        return Path(folder).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return Path(os.path.abspath(folder))


def script_folders(value: Any) -> Optional[List[str]]:
    """The lab's scripts folders as settings.json keeps them: a list, or one folder as text (as Kelvin kept it before
    a lab could have several; "" none). None while nobody has been asked."""
    if value is None:
        return None
    items = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    return [t for t in (_folder_text(f) for f in items) if t]


def covered_by(folders: Iterable[Any], folder: Any) -> Optional[str]:
    """The one of these folders that is this folder (however written) or holds it, as fold_folders folds them; None:
    none does. A folder inside one of the lab's scripts folders is one already: run_script runs its scripts through
    the one that holds it (add_scripts_folder once asked a person for lab_scripts/iv, then said it was kept elsewhere:
    review of 0.3.63)."""
    key = _folder_key(_folder_text(folder))
    for text in script_folders(list(folders)) or []:
        k = _folder_key(text)
        if k == key or k in key.parents:
            return text
    return None


def fold_folders(folders: Any) -> Tuple[List[str], List[str]]:
    """The lab's scripts folders, folded rather than refused: the same folder twice (however written) is kept once, and
    one inside another is left out, as the outer one holds its scripts (an outer one added later takes the place of
    those inside it). Returns the folders in the order given, and what was folded, in words."""
    kept: List[Tuple[str, Path]] = []
    said: List[str] = []
    for text in script_folders(folders if isinstance(folders, str) else list(folders)) or []:
        key = _folder_key(text)
        holder = covered_by([t for t, _ in kept], text)
        if holder is not None:
            said.append("%s is listed already" % text if _folder_key(holder) == key else
                        "%s covers %s" % (holder, text))
        else:
            inner = [(t, k) for t, k in kept if key in k.parents]
            said += ["%s covers %s" % (text, t) for t, _ in inner]
            kept = [x for x in kept if x not in inner] + [(text, key)]
    return [t for t, _ in kept], said


def folder_problem(folder: str, own: Iterable[Any] = ()) -> Optional[str]:
    """Why a folder can't be one of the lab's scripts folders (None: it can): the one rule for each way one is added
    (Settings and Set up, add_scripts_folder's card, kelvin-mcp's --scripts). Named by its full path, a folder that is
    there now; not a drive's root nor the home folder, every file under which would be a script run_script runs; no
    Kelvin run's (a run keeps the script it ran); none of Kelvin's own folders (own: its folder and its data folder,
    as whoever adds it knows them), nor one holding one (a folder a person made inside ~/Kelvin for the lab's scripts
    is theirs, as Settings has always taken it). Settings and --scripts once took C:\\ and the home folder, which
    add_scripts_folder refused (review of 0.3.63)."""
    from ..folderfiles import run_of
    p = Path(_folder_text(folder)).expanduser()
    if not p.is_absolute():
        return "give the folder's full path, such as C:\\Lab\\scripts"
    if not p.exists():
        return "%s does not exist" % p
    if not p.is_dir():
        return "%s is not a folder" % p
    found = _folder_key(str(p))
    if found.parent == found:
        return "%s is a drive's root: name the folder the lab's scripts are in" % p
    if found == _folder_key(str(Path.home())):
        return "%s is the home folder: name the folder the lab's scripts are in" % p
    if run_of(found) is not None:
        return "%s is in a Kelvin run, not the lab's scripts" % p
    for mine in own:
        if not mine:
            continue
        key = _folder_key(str(mine))
        if found == key or found in key.parents:
            return ("%s is Kelvin's own folder, or holds it (%s): Kelvin's own scripts are kept in kelvin_scripts "
                    "(save_script)" % (p, key))
    return None


def reseal(folder: Any, old: Any, new: Any) -> int:
    """Re-encrypt a person's keys (settings.json) and ChatGPT sign-in (chatgpt.json) from one password's cipher to
    another's (None: not encrypted): after a password change, or when a local account is linked to a central one.
    Keys sealed for neither stay as they are. Returns how many were re-encrypted."""
    folder = Path(folder)
    turned = [0]

    def turn(value: Any) -> Any:
        if not value:
            return value
        if _sealed(value):
            plain = old.decrypt(value) if old is not None else None
            if plain is None or _sealed(plain):
                return value   # sealed for another password: kept as it is
        else:
            plain = value
        turned[0] += 1
        return new.encrypt(str(plain)) if new is not None else plain

    path = folder / "settings.json"
    data = _load(path)
    if data:
        for name in SEALED:
            if data.get(name):
                data[name] = turn(data[name])
        for s in data.get("services") or []:
            if isinstance(s, dict) and s.get("api_key"):
                s["api_key"] = turn(s["api_key"])
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    path = folder / "chatgpt.json"
    signin = _load(path)
    if signin:
        if "sealed" in signin:
            inner = old.decrypt(signin["sealed"]) if old is not None else None
            signin = json.loads(inner) if inner and not _sealed(inner) else None
        if signin is not None:
            turned[0] += 1
            out = {"sealed": new.encrypt(json.dumps(signin))} if new is not None else signin
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(out, indent=1), encoding="utf-8")
            os.replace(tmp, path)
    return turned[0]


def unreadable(folder: Any, cipher: Any) -> int:
    """How many of a person's keys (and their ChatGPT sign-in) this cipher can't open: sealed with another password."""
    folder = Path(folder)
    shut = lambda v: _sealed(v) and (cipher is None or cipher.decrypt(v) is None)   # noqa: E731
    data = _load(folder / "settings.json")
    n = sum(1 for name in SECRET | {"account_token"} if shut(data.get(name)))
    n += sum(1 for s in data.get("services") or [] if isinstance(s, dict) and shut(s.get("api_key")))
    signin = _load(folder / "chatgpt.json")
    return n + (1 if "sealed" in signin and shut(signin["sealed"]) else 0)


def _sealed(value: Any) -> bool:
    """A key encrypted for someone else's password (or unreadable here): treated as not set, kept as it is."""
    return isinstance(value, str) and value.startswith("enc:")


class Settings:
    def __init__(self, path: Any):
        self.path = Path(path)
        self._io = threading.RLock()   # one save at a time: from the portal's loop and worker threads (lab_changed)
        self._lab: Dict[str, Any] = _load(self.path)
        self._user: Dict[str, Any] = self._lab   # without accounts, one file
        self.user_path: Optional[Path] = None
        self.cipher: Any = None
        if not self._lab.get("access_key"):
            self._lab["access_key"] = secrets.token_urlsafe(24)
            self._save()

    # ------------------------------------------------------------------ whose settings

    def use(self, path: Optional[Any], cipher: Any = None) -> None:
        """Read a signed-in person's settings (None: nobody is signed in). Their keys are decrypted with cipher."""
        self.user_path = Path(path) if path else None
        self.cipher = cipher
        data = _load(self.user_path)
        if cipher is not None:
            for name in SEALED:
                if _sealed(data.get(name)):
                    data[name] = cipher.decrypt(data[name]) or data[name]
            for s in data.get("services") or []:
                if isinstance(s, dict) and _sealed(s.get("api_key")):
                    s["api_key"] = cipher.decrypt(s["api_key"]) or s["api_key"]
        self._user = data

    def adopt(self, path: Any) -> None:
        """The first account takes over what one person kept before accounts: keys, models, instructions, phones..."""
        path = Path(path)
        if path.exists():
            return
        mine = {k: v for k, v in self._lab.items() if k not in LAB}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(mine, indent=1), encoding="utf-8")
        os.replace(tmp, path)
        for k in mine:
            self._lab.pop(k, None)
        if self._user is self._lab:
            self._user = {}
        self._save()

    def _at(self, name: str) -> Dict[str, Any]:
        return self._lab if name in LAB else self._user

    @property
    def access_key(self) -> str:
        return self._lab["access_key"]

    @property
    def client_key(self) -> str:
        """The key a person's own Python on this computer uses with Kelvin's client API (labharness.client), made the
        first time it is asked for. Unlike the access key it never answers a card, changes a setting or a limit, or
        opens the Terminal: only what the client API lists (web/app.py CLIENT_PATHS)."""
        with self._io:
            if not self._lab.get("client_key"):
                self._lab["client_key"] = secrets.token_urlsafe(24)
                self._save()
            return self._lab["client_key"]

    def get(self, name: str) -> Optional[str]:
        value = self._at(name).get(name)
        if value and not _sealed(value):
            return str(value)
        env = ENV.get(name)
        if env == "GEMINI_API_KEY":
            return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or None
        return os.environ.get(env) if env else None

    def source(self, name: str) -> Optional[str]:
        value = self._at(name).get(name)
        if value and not _sealed(value):
            return "settings"
        return "environment" if self.get(name) else None

    def update(self, values: Dict[str, Any]) -> None:
        """Every value checked first, then all kept: one that can't work (ValueError) keeps none of them."""
        if not isinstance(values, dict):
            raise ValueError("Send the settings as an object of names and values.")
        kept: Dict[str, Any] = {}
        for name, value in values.items():
            if name not in EDITABLE or value is None:
                continue
            value = str(value).strip()
            if name == "instructions":  # read by Kelvin in every conversation
                value = value[:MAX_INSTRUCTIONS]
            if name == "literature":  # literature search sends queries to arXiv and OpenAlex; only "off" is stored
                value = "off" if value.lower() in ("off", "false", "0", "no") else ""
            if name in ("auto_setup", "manuals", "scan_network", "auto_cards"):  # setting up instruments: on unless off
                value = "off" if value.lower() in ("off", "false", "0", "no") else ""
            if name == "collection":  # the instrument collection (collection.py): on unless off; off, no network
                value = "off" if value.lower() in ("off", "false", "0", "no") else ""
            if name == "updates":  # keeping Kelvin up to date (updater.py): auto (the default), ask or off
                value = value if value in ("ask", "off") else ""
            if name == "claude_code":  # Claude Code bridge (temporary): on unless off
                value = "off" if value.lower() in ("off", "false", "0", "no") else ""
            if name == "phone_relay":  # phones through the Kelvin hub (relay.py): on unless off
                value = "off" if value.lower() in ("off", "false", "0", "no") else ""
            if name == "hub_share":  # share chats and run records with the Kelvin team (hubsync.py): off unless on
                value = "on" if value.lower() in ("on", "true", "1", "yes") else ""
            if name == "hub_old_runs":  # also share runs from before Kelvin noted who made them: off unless on
                value = "on" if value.lower() in ("on", "true", "1", "yes") else ""
            if name == "answer_words":  # how long the model is asked to keep answers (brevity.py)
                value = _answer_words(value)
            if name == "thinking":  # how hard the model thinks: medium, high (the default, stored as ""), xhigh or max
                value = value.lower() if value.lower() in THINKING and value.lower() != DEFAULT_THINKING else ""
            if name == "idle_off":  # minutes before light left on with nothing happening goes to safe, or off
                value = _idle_off(value)
            if name == "idle_off_all":  # other outputs (sources, excitations, RF) too: off unless on
                value = "on" if value.lower() in ("on", "true", "1", "yes") else ""
            if name == "text_size":  # the desktop window's zoom (desktop.py), as a factor
                value = _text_size(value)
            if name == "card_language":  # approval cards shown in this language (cardlang.py); "" English, as written
                value = value if value in CARD_LANGUAGES else ""
            if name == "checklist":  # the first-run checklist on the start screen: shown until hidden
                value = "hidden" if value.lower() in ("hidden", "hide", "off", "false", "0", "no") else ""
            if name == "sequence_react":  # a chat answers a stop or failure of its sequence at once: off unless on
                value = "on" if value.lower() in ("on", "true", "1", "yes") else ""
            if name == "compare_models":  # Compare (several models answer at once) in the chat: off unless on
                value = "on" if value.lower() in ("on", "true", "1", "yes") else ""
            if name == "wakes_per_day":  # continuations of a chat by itself in 24 hours: 1 to MOST_WAKES (12)
                from .wakeups import MOST_WAKES, WAKES_PER_DAY
                value = _minutes(value, 1, MOST_WAKES, WAKES_PER_DAY)   # a count, clamped as minutes are
            if name == "ask_folder":  # a folder is asked for each new chat (app or browser): on unless off
                value = "off" if value.lower() in ("off", "false", "0", "no") else ""
            if name == "learn":  # Kelvin may save notes from conversations; only "off" is stored
                value = "off" if value.lower() in ("off", "false", "0", "no") else ""
            if name == "auto_report":  # a report after each run and queue: both (the default), pdf, pptx or off
                value = value if value in ("pdf", "pptx", "off") else ""
            if name == "report_kinds":  # which reports Kelvin keeps up to date: scan, device, project (all by default)
                kinds = [k for k in ("scan", "device", "project") if k in value.split(",")]
                value = "" if len(kinds) == 3 else ",".join(kinds) or "none"
            if name == "webhook" and value and not value.startswith(("https://", "http://")):
                raise ValueError("The notification webhook must be an http(s) URL.")
            if name == "heartbeat" and value and not value.startswith(("https://", "http://")):
                raise ValueError("The heartbeat address must be an http(s) URL.")
            if name == "heartbeat_minutes":  # between heartbeat pings: 1 to 60 minutes
                value = _minutes(value, 1, 60, HEARTBEAT_MINUTES)
            if name == "approval_wait":  # how long a request goes on waiting once it went to the phone, or off
                value = _minutes(value, 5, 720, APPROVAL_WAIT_MINUTES, off=True)
            if name == "smtp_security":  # starttls (the default), ssl or none
                value = value.lower() if value.lower() in ("ssl", "none") else ""
            if name in ("smtp_host", "smtp_port", "smtp_to", "smtp_from"):
                from ..notify import email_from
                mail = {k: (kept[k] or None) if k in kept else self._at(k).get(k)   # with this save's own
                        for k in ("smtp_host", "smtp_port", "smtp_to", "smtp_from")}
                mail[name] = value
                email_from(mail["smtp_host"] or "x", mail["smtp_to"] or "x@y", mail["smtp_port"], None, None, None,
                           mail["smtp_from"])   # ValueError for settings that can't work
            if name == "notify_kinds":  # which notices also go to the webhook
                from ..notify import KINDS
                value = ",".join(k for k in value.split(",") if k in KINDS) or "none"
            kept[name] = value
        for name, value in kept.items():
            if value:
                self._at(name)[name] = value
            else:
                self._at(name).pop(name, None)
        self._save()

    def set_data_dir(self, path: Optional[str]) -> None:
        """The data folder is changed through the runtime (which checks and switches it), never by a plain update."""
        if path:
            self._user["data_dir"] = str(path)
        else:
            self._user.pop("data_dir", None)
        self._save()

    def remember_folder(self, path: Optional[str]) -> None:
        """A folder this person chose for a chat (checked by the portal first): a new chat starts there, and it heads
        their recent folders. None: new chats start in the data folder again."""
        if path:
            self._user["last_folder"] = str(path)
            recent = [p for p in self.recent_folders if p.lower() != str(path).lower()]
            self._user["recent_folders"] = [str(path)] + recent[:MAX_RECENT_FOLDERS - 1]
        else:
            self._user.pop("last_folder", None)
        self._save()

    @property
    def recent_folders(self) -> List[str]:
        kept = self._user.get("recent_folders")
        return [str(p) for p in kept if p] if isinstance(kept, list) else []

    # ------------------------------------------------------------------ the Kelvin hub (hubsync.py)

    def forget_hub_connection(self) -> None:
        """Kelvin 0.3.9 to 0.3.12 connected to the hub on its own (its address, a token and the ids it connected
        with). Sharing goes over the Kelvin account's sign-in now, so what that kept goes, once."""
        if any(name in self._user for name in GONE_HUB):
            for name in GONE_HUB:
                self._user.pop(name, None)
            self._save()

    def installation_id(self) -> str:
        """This Kelvin's own stable id, which the hub keys what it shares by: the computer's, made once."""
        if not self._lab.get("hub_installation"):
            self._lab["hub_installation"] = "urn:uuid:" + str(uuid.uuid4())
            self._save()
        return self._lab["hub_installation"]

    def public(self) -> Dict[str, Any]:
        """What the browser may see: which keys exist and where from, never the keys."""
        return {
            "keys": {name: self.source(name) for name in sorted(SECRET)},
            "local_base_url": self._user.get("local_base_url", ""),
            "local_models": self._user.get("local_models", ""),
            "default_model": self._user.get("default_model", ""),
            "instructions": self._user.get("instructions", ""),
            "learn": self.learning,
            "notify_kinds": self.notify_kinds,
            "reviewer": self._user.get("reviewer", ""),
            "answer_words": self.answer_words,
            "thinking": self.thinking,
            "literature": self._user.get("literature") != "off",
            "auto_setup": self._lab.get("auto_setup") != "off",
            "manuals": self._lab.get("manuals") != "off",
            "scan_network": self._lab.get("scan_network") != "off",
            "auto_cards": self._lab.get("auto_cards") != "off",
            "collection": self._lab.get("collection") != "off",
            "auto_report": self._user.get("auto_report") or "both",
            "report_kinds": self.report_kinds,
            "ask_folder": self._user.get("ask_folder") != "off",
            "text_size": float(_text_size(str(self._user.get("text_size") or 1)) or 1),
            "card_language": self.card_language,
            "checklist": self._user.get("checklist") != "hidden",
            "sequence_react": self._user.get("sequence_react") == "on",
            "compare_models": self._user.get("compare_models") == "on",
            "wakes_per_day": self.wakes_per_day,
            "updates": self.updates,
            "claude_code": self._user.get("claude_code") != "off",          # Claude Code bridge (temporary)
            "own_keys": _own_keys(),   # Kelvin from source: the person's own API keys and services (edition.py)
            "claude_code_path": self._user.get("claude_code_path", ""),
            "hub_share": self._user.get("hub_share") == "on",
            "hub_old_runs": self._user.get("hub_old_runs") == "on",
            "idle_off": self.idle_off_minutes,
            "idle_off_all": self._lab.get("idle_off_all") == "on",
            # email notices: where they go and from which account (its password is among the keys, never shown)
            "email": {"host": self._user.get("smtp_host", ""), "port": self._user.get("smtp_port", ""),
                      "security": self._user.get("smtp_security") or "starttls", "user": self._user.get("smtp_user", ""),
                      "from": self._user.get("smtp_from", ""), "to": self._user.get("smtp_to", "")},
            "heartbeat_minutes": int(self.heartbeat_s // 60),
            "approval_wait": int(self.approval_wait_s // 60),   # 0: declined after the first wait, as before
            "lab_scripts": self.lab_scripts or [],
            "lab_scripts_python": self.lab_scripts_python,
        }

    @property
    def account_hub(self) -> str:
        """The Kelvin hub this computer's people sign in to (central accounts), if one is set here."""
        return str(self._lab.get("account_hub") or "")

    def set_account_hub(self, url: str) -> None:
        if url:
            self._lab["account_hub"] = url
        else:
            self._lab.pop("account_hub", None)
        self._save()

    def put_secret(self, name: str, value: Optional[str]) -> None:
        """A credential of the person's that the browser never sets (the hub's token for them)."""
        if value:
            self._user[name] = value
        else:
            self._user.pop(name, None)
        self._save()

    @property
    def wakes_per_day(self) -> int:
        """How many times in 24 hours one of this person's chats may be continued by itself (wake_me, a reply at
        once to the sequence): their own number, else wakeups.WAKES_PER_DAY. Each continuation is a model turn nobody
        started, on their model use: the person decides, never the AI."""
        from .wakeups import WAKES_PER_DAY
        value = str(self._user.get("wakes_per_day") or "")
        return int(value) if value.isdigit() else WAKES_PER_DAY

    @property
    def answer_words(self) -> int:
        """How many words the model is asked to keep each answer under (brevity.py); 0: any length."""
        value = self._user.get("answer_words")
        if value == "off":
            return 0
        return int(value) if value and value.isdigit() else ANSWER_WORDS

    @property
    def thinking(self) -> str:
        """How hard the model thinks in a turn (providers/base.EFFORT): medium, high (the default), xhigh or max."""
        value = self._user.get("thinking")
        return value if value in THINKING else DEFAULT_THINKING

    @property
    def card_language(self) -> str:
        """The language this person reads approval cards in ("" English, as Kelvin writes them; cardlang.py)."""
        value = str(self._user.get("card_language") or "")
        return value if value in CARD_LANGUAGES else ""

    @property
    def idle_off_minutes(self) -> int:
        """Minutes before outputs left on with nothing happening go to safe; 0: never."""
        value = self._lab.get("idle_off")
        if value == "off":
            return 0
        return int(value) if value and str(value).isdigit() else IDLE_OFF_MINUTES

    def email(self) -> Any:
        """Where email notices go (notify.Email), or None while no server or recipient is set."""
        from ..notify import email_from
        try:
            return email_from(self.get("smtp_host"), self.get("smtp_to"), self.get("smtp_port"),
                              self.get("smtp_security"), self.get("smtp_user"), self.get("smtp_password"),
                              self.get("smtp_from"))
        except ValueError:
            return None

    @property
    def heartbeat_s(self) -> float:
        value = self._user.get("heartbeat_minutes")
        return 60.0 * (int(value) if value and str(value).isdigit() else HEARTBEAT_MINUTES)

    @property
    def approval_wait_s(self) -> float:
        """How long a request nobody answered at the computer waits for an answer from the phone; 0: it doesn't."""
        value = self._lab.get("approval_wait")
        if value == "off":
            return 0.0
        return 60.0 * (int(value) if value and str(value).isdigit() else APPROVAL_WAIT_MINUTES)

    @property
    def updates(self) -> str:
        return self._lab.get("updates") or "auto"

    @property
    def report_kinds(self) -> list:
        raw = self._user.get("report_kinds")
        return ["scan", "device", "project"] if not raw else [k for k in raw.split(",") if k and k != "none"]

    @property
    def notify_kinds(self) -> list:
        from ..notify import DEFAULT_KINDS
        raw = self._user.get("notify_kinds")
        return list(DEFAULT_KINDS) if raw is None else [k for k in raw.split(",") if k and k != "none"]

    @property
    def learning(self) -> bool:
        """May Kelvin save notes from conversations? On unless the user switched it off."""
        return self._user.get("learn") != "off"

    # ------------------------------------------------------------------ other model services (see services.py)

    @property
    def services(self) -> List[Dict[str, Any]]:
        return [s for s in self._user.get("services") or [] if isinstance(s, dict) and s.get("id")]

    def service_key(self, service: Dict[str, Any]) -> Optional[str]:
        from .services import PRESETS
        env = PRESETS.get(service.get("preset", ""), {}).get("env")
        key = service.get("api_key")
        return (key if key and not _sealed(key) else None) or (os.environ.get(env) if env else None) or None

    def service_views(self) -> List[Dict[str, Any]]:
        from .services import view
        return [view(s, "settings" if s.get("api_key") and not _sealed(s["api_key"])
                     else ("environment" if self.service_key(s) else None)) for s in self.services]

    def add_service(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        from .services import MAX_SERVICES, make
        if len(self.services) >= MAX_SERVICES:
            raise ValueError("at most %d services" % MAX_SERVICES)
        service = make(entry, [s["id"] for s in self.services])
        self._user["services"] = self.services + [service]
        self._save()
        return service

    def remove_service(self, service_id: str) -> None:
        kept = [s for s in self.services if s["id"] != service_id]
        if len(kept) == len(self.services):
            raise KeyError("no service %r" % service_id)
        self._user["services"] = kept
        self._save()

    def service_pictures(self, service_id: str, value: Any) -> None:
        """Whether a service's models see pictures: "on", "off", or "" (model by model, vision.py)."""
        from .services import pictures_of
        value = pictures_of(value)
        services = self.services
        found = next((s for s in services if s["id"] == service_id), None)
        if found is None:
            raise KeyError("no service %r" % service_id)
        found.pop("pictures", None)
        if value:
            found["pictures"] = value
        self._user["services"] = services
        self._save()

    # ------------------------------------------------------------------ phones (see remote.py): each person's

    @property
    def devices(self) -> List[Dict[str, Any]]:
        return [d for d in self._user.get("devices") or [] if isinstance(d, dict) and d.get("hash")]

    def device_views(self) -> List[Dict[str, Any]]:
        return [{k: d.get(k) for k in ("id", "name", "role", "created", "last_seen")} for d in self.devices]

    def add_device(self, name: str, role: str, token_hash: str, phone: Optional[str] = None) -> Dict[str, Any]:
        """phone: the id of a phone signed in to its person's Kelvin account, which got this token through the hub;
        it replaces that phone's token from before."""
        device = {"id": "d" + secrets.token_hex(4), "name": name, "role": role, "hash": token_hash,
                  "created": time.time(), "last_seen": None}
        kept = self.devices
        if phone:
            device["phone"] = phone
            kept = [d for d in kept if d.get("phone") != phone]
        self._user["devices"] = kept + [device]
        self._save()
        return device

    def remove_phone(self, phone: str) -> bool:
        """Forget a phone of this person's Kelvin account (it signed out, or removed this computer): the token it got
        through the hub, and that it reached Kelvin there."""
        kept = [d for d in self.devices if d.get("phone") != phone]
        seen = [p for p in self.hub_phones if p["id"] != phone]
        if not phone or len(kept) == len(self.devices) and len(seen) == len(self.hub_phones):
            return False
        self._user["devices"] = kept
        self._user["hub_phones"] = seen
        self._save()
        return True

    @property
    def hub_phones(self) -> List[Dict[str, Any]]:
        """This person's phones that reached Kelvin through the Kelvin hub, each {id, name, last}: with the Kelvin app
        open, they see requests and alarms from anywhere."""
        return [p for p in self._user.get("hub_phones") or [] if isinstance(p, dict) and p.get("id")]

    def saw_hub_phone(self, phone: str, name: str) -> None:
        """A phone of this person reached Kelvin through the hub. Written at most hourly for each phone: the app asks
        every few seconds while it is open."""
        phones, now = self.hub_phones, time.time()
        old = next((p for p in phones if p["id"] == phone), None)
        if not phone or old is not None and old.get("name") == name and now - float(old.get("last") or 0) < 3600:
            return
        kept = [p for p in phones if p["id"] != phone]
        self._user["hub_phones"] = (kept + [{"id": phone, "name": name, "last": now}])[-20:]
        self._save()

    def remove_device(self, device_id: str) -> None:
        kept = [d for d in self.devices if d["id"] != device_id]
        if len(kept) == len(self.devices):
            raise KeyError("no such phone %r" % device_id)
        self._user["devices"] = kept
        self._save()

    def touch_device(self, device_id: str, when: float) -> None:
        for d in self._user.get("devices") or []:
            if d.get("id") == device_id:
                d["last_seen"] = when
                self._save()

    @property
    def phone(self) -> Tuple[bool, int]:
        """Phone access on or off, and its port."""
        from .remote import PHONE_PORT
        return self._lab.get("phone") == "on", int(self._lab.get("phone_port") or PHONE_PORT)

    def switched_off(self, lab: str) -> List[str]:
        """The instruments a person switched off in this lab (Lab panel): Kelvin sends them nothing. Everyone's,
        like the instruments."""
        off = self._lab.get("instruments_off")
        names = off.get(str(lab)) if isinstance(off, dict) else None
        return [str(n) for n in names] if isinstance(names, list) else []

    def set_switched_off(self, lab: str, names: List[str]) -> None:
        off = dict(self._lab.get("instruments_off") or {})
        if names:
            off[str(lab)] = sorted(set(names))
        else:
            off.pop(str(lab), None)
        if off:
            self._lab["instruments_off"] = off
        else:
            self._lab.pop("instruments_off", None)
        self._save()

    def hands_on(self) -> Optional[Dict[str, Any]]:
        """A person's hands-on-the-sample lock (who, since), kept across restarts: the setup's, not a person's."""
        h = self._lab.get("hands_on")
        return h if isinstance(h, dict) and h.get("since") else None

    def set_hands_on(self, hands: Optional[Dict[str, Any]]) -> None:
        """The lock as it is, with what it set to safe (changed: [key, before, value] each), which the unlock says
        after a restart too (a restart once lost it: smu.compliance_I at 1 nA went unsaid)."""
        if hands:
            kept: Dict[str, Any] = {"by": str(hands.get("by") or ""), "since": str(hands.get("since") or "")}
            if hands.get("account"):   # whose hands, by name, after a restart too
                kept["account"] = str(hands["account"])
            plain = (str, int, float, bool, type(None))
            changed = [[str(c[0]), c[1], c[2]] for c in hands.get("changed") or []
                       if isinstance(c, (list, tuple)) and len(c) == 3 and isinstance(c[1], plain)
                       and isinstance(c[2], plain)]
            if changed:
                kept["changed"] = changed
            if hands.get("account"):   # who locked it, signed in: they unlock it themselves after a restart too
                kept["account"] = str(hands["account"])
            self._lab["hands_on"] = kept
        else:
            self._lab.pop("hands_on", None)
        self._save()

    @property
    def lab_scripts(self) -> Optional[List[str]]:
        """The folders of the scripts the lab runs its instruments with, which Kelvin reads to set them up (scripts.py)
        and the only ones run_script runs from: [] once a person said there are none, None while nobody has been
        asked. One folder kept as text, as before a lab could have several, is a list of it until they change."""
        return script_folders(self._lab.get("lab_scripts"))

    def lab_scripts_with(self, folders: Any, own: Iterable[Any] = ()) -> Tuple[List[str], List[str]]:
        """The lab's scripts folders as they would be (folders: a list, or one as text; "" none), folded
        (fold_folders), with what was folded in words; nothing is kept. ValueError: one not named before can't be
        one (folder_problem; own: Kelvin's own folders, LabRuntime.kelvin_folders)."""
        before = {_folder_key(f) for f in self.lab_scripts or []}
        wanted = script_folders(folders if isinstance(folders, str) else list(folders or [])) or []
        own = list(own)
        for f in wanted:
            problem = folder_problem(f, own) if _folder_key(f) not in before else None
            if problem:
                raise ValueError(problem)
        return fold_folders(wanted)

    def set_lab_scripts(self, folders: Any, own: Iterable[Any] = ()) -> Tuple[List[str], List[str]]:
        """Keep the lab's scripts folders (lab_scripts_with; [] or "": there are none), as a list."""
        kept, said = self.lab_scripts_with(folders, own)
        self._lab["lab_scripts"] = kept
        self._save()
        return kept, said

    def add_lab_scripts(self, folder: Any, own: Iterable[Any] = ()) -> Tuple[List[str], List[str]]:
        """One folder added to the lab's scripts folders as they are now, and kept (set_lab_scripts): an add that read
        the folders first keeps one taken off meanwhile off. ValueError: it can't be one (folder_problem)."""
        text = _folder_text(folder)
        if not text:
            raise ValueError(folder_problem(text))
        return self.set_lab_scripts((self.lab_scripts or []) + [text], own)

    def remove_lab_scripts(self, folder: str) -> List[str]:
        """One of the lab's scripts folders taken off (the last one off: there are none). KeyError: it isn't one."""
        key = _folder_key(_folder_text(folder))
        now = self.lab_scripts or []
        kept = [f for f in now if _folder_key(f) != key]
        if len(kept) == len(now):
            raise KeyError("%s is not one of the lab's scripts folders" % _folder_text(folder))
        self._lab["lab_scripts"] = kept
        self._save()
        return kept

    @property
    def lab_scripts_python(self) -> str:
        """The Python a person set for running the lab's scripts (run_script); "" lets Kelvin find one that has what
        each script imports (scriptrun.python_for)."""
        return str(self._lab.get("lab_scripts_python") or "")

    def set_lab_scripts_python(self, python: str) -> None:
        self._lab["lab_scripts_python"] = str(python or "").strip()
        self._save()

    def set_phone(self, on: bool, port: int) -> None:
        if not 1024 <= int(port) <= 65535:
            raise ValueError("the port must be between 1024 and 65535")
        self._lab["phone"] = "on" if on else "off"
        self._lab["phone_port"] = int(port)
        self._save()

    def _save(self) -> None:
        def write(path: Path, data: Dict[str, Any]) -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
            for attempt in range(IN_USE_TRIES):   # Windows: a file another program has open a moment (a virus scanner)
                try:
                    os.replace(tmp, path)
                    return
                except PermissionError:
                    if attempt == IN_USE_TRIES - 1:
                        raise
                time.sleep(min(0.05, 0.005 * (attempt + 1)))

        with self._io:   # two saves at once once shared settings.tmp, and one failed (WinError 32)
            write(self.path, self._lab)
            if self.user_path is not None and self._user is not self._lab:
                mine = json.loads(json.dumps(self._user))
                if self.cipher is not None:   # their password protects their keys
                    for name in SEALED:
                        if mine.get(name) and not _sealed(mine[name]):
                            mine[name] = self.cipher.encrypt(str(mine[name]))
                    for s in mine.get("services") or []:
                        if isinstance(s, dict) and s.get("api_key") and not _sealed(s["api_key"]):
                            s["api_key"] = self.cipher.encrypt(str(s["api_key"]))
                write(self.user_path, mine)
