"""Kelvin's client API: a person's own Python drives the lab through the Kelvin running on this computer, as that
person, through the same safety gate and the same approval cards as the portal's buttons (docs/agents.md, "Your own
Python"). Standard library only, Python 3.6 or later:

    from labharness.client import Kelvin
    k = Kelvin()                                   # finds the Kelvin app on this computer and its client key
    done = k.run({"plan": "iv", "sweep": {"smu.V": {"from": 0, "to": 1, "points": 11}}, "measure": ["smu.I"]})
    print(done["run_id"], done["status"])          # its card was answered in the portal, then it ran
    rows = k.data(done["run_id"])["rows"]
    k.add("script: leak_check.py\\nparams: {VMAX: 0.5}")
    k.start()                                      # the queue's one card, in the portal; returns once answered
    k.wait()                                       # until the queue has finished or paused
    print(k.tool("query_runs", sql="select run_id, status from runs order by started desc limit 5"))

Each change goes through the queue as a person's Run or Start does, so it is theirs in the lab's record ("a person
(python)") and its card waits in the portal's Lab panel for the person signed in there (the queue's card covers its
scripts by their sha256, as ever). The client never answers a card, turns auto mode on, gives the owner's PIN, locks or
unlocks Hands on the sample, or changes a setting or a limit: those stay a person's, in the portal. Lookups (tool) are
Kelvin's read-only tools, seeing the lab's shared work as an agent over MCP does.

It reads where Kelvin listens from ~/Kelvin/app.json and its client key from ~/Kelvin/settings.json (made when the
portal starts); KELVIN_URL and KELVIN_CLIENT_KEY, or Kelvin(url=..., key=...), say them otherwise."""
import base64
import json
import os
import time
import urllib.error
import urllib.request

FINISHED = ("done", "failed", "stopped", "skipped")


class KelvinError(RuntimeError):
    """Kelvin refused or couldn't do what was asked, in its own words (a declined card, a refused item, a lookup that
    failed), or isn't there."""

    def __init__(self, message, status=None):
        RuntimeError.__init__(self, message)
        self.status = status


def _home(home=None):
    if home:
        return str(home)
    return os.environ.get("KELVIN_HOME") or os.path.join(os.path.expanduser("~"), "Kelvin")


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _text(item):
    """A queue item as the queue takes it: its YAML text, or a mapping (JSON is YAML too)."""
    if isinstance(item, dict):
        return json.dumps(item)
    if not isinstance(item, str) or not item.strip():
        raise ValueError("an item is a plan, a step or a script item: its YAML text, or a mapping")
    return item


class Kelvin(object):
    """The Kelvin on this computer, for the person signed in to it."""

    def __init__(self, url=None, key=None, home=None, timeout=60.0, agent=""):
        """agent: an agent asks through it, not the person (kelvin-mcp beside the app: "mcp"): the lab's record
        says the agent did what it asks, and its cards still wait in the portal for the person signed in there."""
        self.agent = str(agent or "")
        home = _home(home)
        if url is None:
            url = os.environ.get("KELVIN_URL")
        if url is None:
            port = _read_json(os.path.join(home, "app.json")).get("port")
            if not port:
                raise KelvinError("the Kelvin app isn't running on this computer (no %s): open it, or give "
                                  "Kelvin(url=...)" % os.path.join(home, "app.json"))
            url = "http://127.0.0.1:%d" % int(port)
        if key is None:
            key = os.environ.get("KELVIN_CLIENT_KEY") or _read_json(os.path.join(home, "settings.json")).get(
                "client_key")
        if not key:
            raise KelvinError("no client key in %s: the Kelvin portal makes one when it starts (this version or "
                              "later); or give Kelvin(key=...)" % os.path.join(home, "settings.json"))
        self.url, self.key, self.timeout = url.rstrip("/"), key, float(timeout)

    # ------------------------------------------------------------------ the wire

    def _call(self, method, path, body=None, raw=False):
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"X-Kelvin-Client": self.key, "Content-Type": "application/json"}
        if self.agent:
            headers["X-Kelvin-Agent"] = self.agent
        request = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as r:
                status, payload = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, payload = e.code, e.read()
        except (urllib.error.URLError, OSError) as e:
            raise KelvinError("Kelvin isn't answering at %s (%s): is the Kelvin app open?" % (
                self.url, getattr(e, "reason", e)))
        if raw and status == 200:
            return payload
        try:
            answer = json.loads(payload.decode("utf-8") or "{}")
        except ValueError:
            answer = {"error": payload.decode("utf-8", "replace")[:300]}
        if status >= 400:   # (a lookup that failed says why in its text)
            raise KelvinError(str(answer.get("error") or answer.get("text") or answer) if isinstance(answer, dict)
                              else str(answer), status)
        return status, answer

    def _settled(self, status, answer, timeout=None, every=1.0):
        """An action's own answer; one that waits for a person's card (202 {later}) is followed until it has one."""
        if status != 202 or not isinstance(answer, dict) or not answer.get("later"):
            return answer
        end = None if timeout is None else time.time() + timeout
        while True:
            _, later = self._call("GET", "/api/later/%s" % answer["later"])
            if later.get("done"):
                body = later.get("body") or {}
                if int(later.get("status") or 200) >= 400:
                    raise KelvinError(str(body.get("error") or body), later.get("status"))
                return body
            if end is not None and time.time() > end:
                raise KelvinError("still waiting for a person's answer on the card in the portal", 202)
            time.sleep(every)

    # ------------------------------------------------------------------ the lab and its queue

    def state(self):
        """The Lab panel's state: the instruments, what runs, the cards waiting (as the portal polls it)."""
        return self._call("GET", "/api/state")[1]

    def queue(self):
        """The queue (the portal's Sequence): its items, each with its status and run, and its state."""
        return self._call("GET", "/api/queue")[1]

    def add(self, item, position=None, note=""):
        """An item added to the queue, not started (a plan, a step or a script item): its words."""
        body = {"op": "add", "text": _text(item), "note": note}
        if position is not None:
            body["position"] = int(position)
        return self._call("POST", "/api/queue", body)[1].get("message", "")

    def start(self, timeout=None):
        """Start the queue: its one card waits in the portal for the person; returns its words once answered (a no:
        KelvinError). timeout: the longest to wait for the answer (None: as long as it takes)."""
        status, answer = self._call("POST", "/api/queue", {"op": "start"})
        return self._settled(status, answer, timeout).get("message", "")

    def run(self, item, wait=True, timeout=None, every=1.0):
        """A person's Run of one item (a plan, a step or a script item): at the front of the queue and started, its
        card in the portal, run on its own. wait: until it has finished, then {item, status, run_id, message};
        without: once its card was answered, {item, message}."""
        status, answer = self._call("POST", "/api/queue", {"op": "run", "text": _text(item)})
        answer = self._settled(status, answer, timeout, every)
        ids = answer.get("added") or []
        out = {"item": ids[-1] if ids else None, "message": answer.get("message", "")}
        if not wait or out["item"] is None:
            return out
        end = None if timeout is None else time.time() + timeout
        while True:
            q = self.queue()
            mine = next((i for i in q.get("items") or [] if i.get("id") == out["item"]), None)
            if mine is None:
                raise KelvinError("its item was taken out of the queue before it finished")
            if mine.get("status") in FINISHED:
                out.update(status=mine["status"], run_id=mine.get("run_id"), message=mine.get("message") or
                           out["message"])
                return out
            if mine.get("status") == "waiting" and q.get("state") not in ("running", "pausing"):
                # the queue was pausing as it was asked: it waits next in line for the queue's next Start
                raise KelvinError("it waits next in line for the queue's next start: %s" % out["message"])
            if end is not None and time.time() > end:
                raise KelvinError("it is still %s" % mine.get("status"))
            time.sleep(every)

    def wait(self, timeout=None, every=2.0):
        """Until the queue is no longer running or pausing; the queue then."""
        end = None if timeout is None else time.time() + timeout
        while True:
            q = self.queue()
            if q.get("state") not in ("running", "pausing"):
                return q
            if end is not None and time.time() > end:
                raise KelvinError("the queue is still %s" % q.get("state"))
            time.sleep(every)

    def pause(self):
        """Pause the queue after the item that is running."""
        return self._call("POST", "/api/queue", {"op": "pause"})[1].get("message", "")

    def stop(self, queue=True):
        """The Stop button: the run in progress ends (its drives to safe, or held where the lab says), and with queue
        the queue too."""
        return self._call("POST", "/api/runs/stop", {"queue": bool(queue)})[1]

    def save_queue(self, name, items=None):
        """The sequence kept under a name (every item, or those numbered), its words naming each one kept."""
        body = {"op": "save", "name": name}
        if items is not None:
            body["items"] = list(items)
        return self._call("POST", "/api/queue", body)[1].get("message", "")

    def load_queue(self, name):
        """A kept sequence's items, added at the end of the queue."""
        return self._call("POST", "/api/queue", {"op": "load", "name": name})[1].get("message", "")

    # ------------------------------------------------------------------ results

    def runs(self, limit=20):
        """The latest runs, newest first."""
        return self._call("GET", "/api/runs?limit=%d" % int(limit))[1].get("runs") or []

    def data(self, run_id):
        """A run's data as the Runs pane plots it: {axes, scalars, rows, traces, analysis, meta}."""
        return self._call("GET", "/api/runs/%s" % run_id)[1]

    def export(self, run_id, format="csv"):
        """A run's data file, as bytes (csv, xlsx or npz), as the portal's download gives it."""
        return self._call("GET", "/api/runs/%s/export?format=%s" % (run_id, format), raw=True)

    def tools(self):
        """The lookups tool() may call: Kelvin's read-only tools, each {name, description, schema}."""
        return self._call("GET", "/api/tools")[1].get("tools") or []

    def tool(self, name, **args):
        """One of Kelvin's read-only tools (find_runs, query_runs, describe_run, get_run_data, lab_status, ...): its
        answer's text. One that changes the lab isn't here: run, add and start are."""
        answer = self._call("POST", "/api/tools/%s" % name, {"args": args})[1]
        return answer.get("text", "")

    def call_tool(self, name, args=None):
        """One of the lookups' whole answer, {ok, text, images: [base64 PNG]}: one that failed has ok false and its
        own words, as an MCP tool's error (kelvin-mcp beside the app)."""
        try:
            return self._call("POST", "/api/tools/%s" % name, {"args": dict(args or {})})[1]
        except KelvinError as e:
            if e.status == 400:
                return {"ok": False, "text": str(e), "images": []}
            raise

    def pictures(self, name, **args):
        """As tool, for one that draws (look_at, plot_runs): its pictures, as PNG bytes."""
        answer = self._call("POST", "/api/tools/%s" % name, {"args": args})[1]
        return [base64.b64decode(p) for p in answer.get("images") or []]
