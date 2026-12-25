# Development

Running Kelvin from a checkout, testing it, how the code is laid out, and how a release is made.

## Run the portal from source

The same chat site runs from a checkout, which is handy for development. It needs Python ≥ 3.10:

```bash
python -m venv .venv
```

```bash
.venv/Scripts/python -m pip install -e ".[web]"
```

```bash
.venv/Scripts/kelvin
```

The last command opens `http://127.0.0.1:8770` in your browser. Bookmark that link: the access key after `#` stays the same between restarts. Kelvin opens the lab set up in `~/Kelvin/lab.yaml` (none yet: a lab with no instruments, until **Lab** → **Set up…** finds them); a model needs an API key, the ChatGPT plan or, from source, Claude Code. Kelvin has no virtual lab and no scripted demo model (removed 2026-10-29). The tests have their own simulated lab, `tests/simlab` (`build_virtual_lab()`, its cards, lab config and toy physics), which is never shipped.

## Run the tests

Requires Python ≥ 3.9 and PyYAML. No hardware is needed: the tests run on `tests/simlab`, a simulated lab of common instruments.

```bash
python -m pytest
```

If a pytest plugin installed elsewhere breaks collection, set `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`.

To judge a change to the chat agent by numbers rather than impressions, the lab benchmark in `bench/` runs lab tasks on a simulated lab through two versions of Kelvin and through Claude Code, on your own Claude plan, grades each episode and compares the arms: see [bench/README.md](../bench/README.md). Its own tests run with `python -m pytest bench/tests`; the suite above leaves them out.

## Working together

Set up a checkout (Python ≥ 3.10 for everything; the core alone runs on 3.9):

```bash
python -m venv .venv
```

```bash
.venv/Scripts/python -m pip install -e ".[web,dev]"
```

```bash
.venv/Scripts/python -m pytest
```

- Work on a branch and open a pull request into `main`. GitHub Actions runs the tests on Python 3.9 (core) and 3.13 (everything) for every push and PR.
- [VISION.md](../VISION.md) is the spec. [ARCHITECTURE.md](../ARCHITECTURE.md) records the design decisions and the build order; update it when a decision changes.
- Never commit API keys, lab data, or a machine-specific `.mcp.json`. `.gitignore` already excludes them; keys live in `~/Kelvin/users/<name>/settings.json`.
- Changes to the safety gate (`gate.py`), the card format (`cards.py`) or the approval path need a test that shows the rule holds.
- Changing a card Kelvin brings (`src/labharness/data/cards/`): add the new version's SHA-256 to `src/labharness/data/card_versions.json`; `tests/test_collection.py` fails with the line to add. Kelvin knows every version of its own cards that way, so a copy of an older one in the instrument collection never replaces the card it brings.

## Releasing

To publish a new version: bump the version in `src/labharness/_version.py`, `pyproject.toml` and the README's download button (`tests/test_version.py` fails if one is left behind), then push a tag such as `v0.3.21`. GitHub builds both apps, tests them, and publishes the release in the public repository [Houchen181/Kelvin](https://github.com/Houchen181/Kelvin), which holds the published releases and the instrument collection; the source is here. The tag must match the version. Publishing there needs the repository secret `PUBLIC_RELEASES_TOKEN`: a fine-grained personal access token with **Contents: read and write** on Houchen181/Kelvin only.

Installed Kelvins find the release by themselves (`updater.py`): twice a day they look at the releases for their channel, download the installer, check it against the SHA-256 digest GitHub reports for the file, and install it when Kelvin closes (or at once with **Restart to update**). Published builds look at Houchen181/Kelvin and private builds at this repository, kelvin-dev; both are public, so neither needs a sign-in (the GitHub CLI, `gh`, signed in on that computer is only the fallback). On macOS Kelvin only says a new version is out and links to it.

## Claude Code bridge (temporary)

Kelvin can use the Claude Code on the person's own computer: chats answered on their Claude plan (models **Claude Opus / Sonnet / Haiku (Claude Code)**), and `operate_computer`, where Claude works the screen, mouse and keyboard through Kelvin's screen tools for programs without an API. It is to be removed.

- **In every Kelvin:** from source, the private build and the published app (published builds have it since 0.3.50). Kelvin only starts the unmodified `claude` program the person installed and signed in to, and never reads its credentials.
- **Needs:** the Claude Code command line, signed in (`claude`, then `/login`). Kelvin finds it on PATH or in `~/.local/bin` (on a Mac also in `/opt/homebrew/bin` and `/usr/local/bin`); otherwise give its path in Settings → **Claude Code on this computer**, which also shows whether it is signed in and switches the bridge off per person.
- **Chats:** each answer is one `claude -p` run that lasts from its first step to its last, with Claude Code's own tools off and Kelvin's system prompt (`web/providers/claudecode_native.py`). Kelvin's tools are Claude Code's own: an MCP server inside Kelvin (`--mcp-config` of type `sdk`, answered over the control messages on `claude`'s standard input and output, as Claude Code's SDKs do), so the model makes real tool calls and thinks on from step to step. Claude Code waits while Kelvin runs each call in its own loop (`_run_call`, `_work`, `_dispatch`: the safety gate, approval cards, Stop, the lab lock, attribution, outside text marked); the person's messages meanwhile go in with the results. A step is one message of the model's with all its calls: Kelvin's tools say `readOnlyHint`, Claude Code's only word for letting a server's calls run side by side, so it asks for them together (it allows them all anyway, and what a call may change is the gate's to decide). A chat's answer ends its run when the answer ends (`Provider.end_answer`); a second opinion's or an analysis's run left waiting ends after 15 minutes. Kelvin notes by key what each session took in (the echo of a message, the result it was answered with: `bridge-sessions.json` beside the runs, no words), so a resumed session is never sent again what it already has. Pictures go as pictures: in the person's messages as image blocks, in results (`look_at`'s plots and frames) as the MCP result's images. Between answers Claude Code keeps the conversation as one of its sessions (in `~/.claude/projects/`, which Claude Code deletes after 30 days by default; never for an incognito chat, a second opinion or an analysis), and the next answer goes on in it (`--resume`, with `--system-prompt-snapshot off`) when the chat is as the session left it: the same model, no summary of earlier turns since, and the chat's prompt as the session began with it. Kelvin writes a chat's prompt again only with a summary or after an update of its own instructions or tools, and then sets aside the changes to the chat's setup that earlier messages told (the new prompt holds the setup as it is now); a session that read them would go on believing them, so a new one starts. Otherwise too, a new session starts with the conversation so far as its first message. Each tool is listed as always loaded (never behind Claude Code's tool search) and allowed results up to 500,000 characters; with a `claude` older than 2.1.304 Kelvin cuts results past 40,000 characters, saying so.
- **Stop ends all of it:** Stop, the time limit or a chat that goes away ends `claude` with every process it started (`taskkill /T` on Windows, its own process group elsewhere): an npm install's `claude` is a launcher running node, which once answered on after the launcher alone was ended. The sign-in check (`claude auth status`) waits 20 s at most for the program, never for its output.
- **The text protocol,** for a `claude` that can't take Kelvin's tools as its own (too old, or its settings keep the MCP server from it: Kelvin then says so once and keeps to it) and for a turn without tools (a summary, a second opinion's plain answer): each turn is one `claude -p` run of the whole conversation, Kelvin's tools described as `<tool_call name="...">{json}</tool_call>`, Kelvin running the calls in its own loop as above.
  - Claude models often write calls in their own `<invoke name="..."><parameter name="...">` form (sometimes inside `<function_calls>`). Kelvin reads that form too. When a turn has both forms, only the `<tool_call>` calls run (the model was correcting itself), and an `<invoke>` call written several times runs once. No call markup is ever shown as text; markup quoted in inline code (words about it, an example) stays text and doesn't run.
  - Nothing stops the model after a call, so it sometimes writes the result itself. The turn ends where the model starts a `<tool_result>` (or the person's next message): that part is never shown or kept, and calls written after it don't run.
  - A turn with call markup but no call Kelvin can run is asked once more, with a note saying why. If the second answer has the same problem, the chat says that nothing ran. A call that isn't closed, or whose arguments can't be read, doesn't run; the model is told to send it again.
  - Pictures reach the model: a photo the person attaches, and Kelvin's own plots and frames (`look_at`). A conversation with pictures goes to `claude -p --input-format stream-json` as one user message, the transcript as text blocks with each picture as an image block where it came (in the person's message, or the tool result that showed it), as Claude Code's own SDKs send them. Without pictures the transcript goes in as plain text.
- **Operating the computer:** `operate_computer` runs `claude -p` with only Kelvin's screen tools (`python -m labharness.screen`, or `Kelvin.exe --screen-mcp`). Each step shows under the tool's step in the chat and goes to the record (`computer` events, by Claude Code). A person approves each task first, with the task and time limit shown (never Kelvin itself or auto mode), and while it runs the Kelvin computer's browser can only read (the Analysis pane's working out and its CSV too) and do what makes the lab safer: Stop, Bring to safe, an alarm's Got it, the restart card's safe (anything else, from approvals and settings to a rollback, Hands on the sample, a sample's protection or keeping a fit, is HTTP 423), so a click can never stand in for a person's yes. Stop ends it. Screenshots use the system's own calls (Windows GDI; macOS screencapture and sips) and Kelvin's own PNG writer, so they need no image library; a screen Windows can't copy (locked, asleep, the sign-in screen) is reported as that. Mouse and keyboard work on Windows; on macOS they need pyobjc's Quartz.
- **The private build:** push a tag `private-vX.Y.Z` (the version in `_version.py`). GitHub builds the Windows installer with `_private_build.py` (gitignored, never committed) as a pre-release, `Kelvin-Setup-X.Y.Z-private.exe`, never marked latest. It has the same app id and folder as the published installer, so it replaces the installed Kelvin like any update; a private Kelvin then updates itself from later `private-v` pre-releases, a published one from `v` releases. Both have the bridge; the release check fails if a build is missing it. The README's Windows download points to the rolling pre-release `private-latest`, which each private tag refreshes with its installer as `Kelvin-Setup-private.exe` (GitHub's `releases/latest` can't point at a pre-release); installed Kelvins ignore that tag and update from the numbered ones. To try a build locally: run `pyinstaller packaging/kelvin.spec --noconfirm --distpath dist/local --workpath build/local`; `Kelvin.exe --self-test` says whether the bridge is in. Don't keep such a copy next to the installed Kelvin.
- **Removing it:** delete `claudecode.py`, `screen.py`, `web/providers/claudecode_provider.py`, `web/providers/claudecode_native.py`, `tests/test_claude_code.py` and `tests/fake_claude.py`, and the code marked "Claude Code bridge" in `web/app.py`, `web/agent.py`, `web/providers/base.py`, `web/settings.py`, `agent/runtime.py`, `desktop.py`, `packaging/kelvin_app.py` and the Settings section in `index.html`/`app.js`.

## Code layout

The Python package is still called `labharness` (`import labharness`); the product, commands and repo are Kelvin.

| Path | What it is |
|---|---|
| `src/labharness/cards.py` | Instrument card schema: parameters tagged measure/drive, safe values, limits, ramps, health checks |
| `src/labharness/scpi.py` | SCPI command templates (short/long forms, optional nodes, compound commands) |
| `src/labharness/labconfig.py` | Lab config (lab limits, rates, guards, interlocks, trust) and project envelopes |
| `src/labharness/gate.py` | The safety gate |
| `src/labharness/lablock.py` | Who works the lab: one change at a time (the lab's lock), and readings beside it, each instrument's own lock. A change says which instruments it uses as it takes the lab (`acquire(names=…)`), and waits only for the readings of those; a person's action that can't have the lab within 30 s says what has it (`runtime.LabBusy`, 409), never waiting out a run |
| `src/labharness/plans.py`, `engine.py` | Plan format; validate → preflight (reused for 10 min for measuring plans) → approve → run → log; a dry run only when asked or in auto mode |
| `src/labharness/reports/` | Reports: gathering runs and the log (`collect.py`), shared plot layout (`chart.py`), the PDF and PowerPoint writers |
| `src/labharness/web/remote.py`, `relay.py` | Phone access: each phone's token and role, the network listener, the firewall rule; phones through the Kelvin hub |
| `src/labharness/monitor.py`, `notify.py` | Watches and alarms on a background thread, including instruments that stop answering (from each instrument's `health`) and garbled replies (one latched comms fault); it never waits behind an instrument other work has (`instrument.patience`: busy, not read this round), sends drives to safe on threads of their own, and a watchdog thread says when a look at the lab is held up; in-app notices, the optional webhook and email, and the heartbeat |
| `src/labharness/adapters.py`, `discovery.py` | VISA/serial connections for real instruments; the read-only scan that matches instruments to cards |
| `src/labharness/collection.py` | The instrument collection from the public repository (`Houchen181/Kelvin`, where published builds update from; never the private source): the pinned, checked copy in `~/Kelvin/collection`, its cards, the instruments it knows without a card, and its experiments mapped to a lab's instruments |
| `src/labharness/eventlog.py` | Append-only event log; one folder per run (plan, snapshots, data, meta) |
| `src/labharness/sim/` | Twins that answer the card's own commands, plus a toy sample |
| `src/labharness/agent/` | MCP server (`server.py`; beside the running Kelvin app, `attached.py`: the app's lookups and queue through the client API, cards in the app), plain-text tool answers (`runtime.py`), approval page (`approval.py`, `ui.html`; also who did what, in words: `actor_text`, `done_by`, `who_text`, and who stopped the lab: `stop_said`), and how a runtime is wired as an installation has it (`wiring.py`: `build_runtime`, used by the app, `kelvin-mcp` and tests that need the owner's PIN, roles and the watches running; with `keeps_config`, as the app, the lab config it keeps: each instrument's folder and every version of the config, which `kelvin-mcp` leaves to the app) |
| `src/labharness/web/` | The portal: web API (`app.py`), chat loop (`agent.py`), short answers (`brevity.py`), one module per model provider (`providers/`), which models see pictures (`vision.py`), the Kelvin hub's models (`hubmodels.py`, `providers/hub.py`), the folders a browser on the Kelvin computer chooses from (`browse.py`), chats and settings, browser UI and the logo (`static/`). The page never scrolls as a whole, only its named regions (`data-region`); its one scale is a CSS zoom on `<html>` (`--zoom`, `Kelvin.zoom()`; Auto by the window, `autoZoom`: 100 % on a big window, a touch screen or under 1000 px wide, 85 % under 680 px tall, 90 % otherwise; Settings → Page size overrides it; lengths from the window as `calc(N * var(--vh))`, never a raw `vh`), with three density tiers by height (`fitTiers` in `app.js`: `fit-roomy`, `fit-compact`, `fit-tight`, and their tokens); one switch (`.switch`); questions asked in the page (`Kelvin.askYes`, `Kelvin.askText`; the approvals page, `agent/ui.html`, has its own `ask`), never `confirm()` or `prompt()`. `tests/test_fit_rules.py` holds these rules |
| `src/labharness/data/` | Kelvin's own instrument cards (`cards/instruments/`); `card_versions.json`, every version of the cards Kelvin brings; the portal's map and Kelvin's skills |
| `src/labharness/hub/` | The Kelvin hub: online accounts across labs and the work Kelvins share (`db.py`), its web server and API (`server.py`, `kelvin-hub`), the model gateway (`llm.py`), models.dev's list of models that see pictures and their prices (`catalog.py`), PDF pages drawn as pictures (`drawing.py`, `pdfdraw.py`), and a Kelvin's side of it (`client.py`; in the portal, `web/hubsync.py`: Settings → Account → Kelvin hub, and the background sync). See [hub.md](hub.md) |
| `src/labharness/desktop.py` | The desktop app: the portal in a native window, one copy at a time, `--self-test`; on quitting, requests still being answered get 3 s, then the instruments are closed (by the launcher itself if the portal's closing never gets there) |
| `packaging/` | PyInstaller recipe (`kelvin.spec`), Windows installer (`kelvin.iss`), app icons (`make_icons.py`, `icons/`, and the iPhone app's) |
| `ios/` | Kelvin for iPhone: SwiftUI app, the KelvinKit package, XcodeGen spec. See [ios.md](ios.md) |
| `bench/` | The lab benchmark of the chat agent: tasks, arms, grading and reports. See [bench/README.md](../bench/README.md) |

## Brand

| | |
|---|---|
| Name | Kelvin, "the coolest cat in the lab" |
| Mark | a sleeping cat beside a snowflake: [`kelvin.svg`](../src/labharness/web/static/kelvin.svg) |
| Colors | navy `#1b3a5c`, ice `#2f6fb0`, frost `#e8f2fc`, snowflake `#8cc4f2` |
| Charts | keep the validated data palette in `app.css` (`--series-1`, `--s1`…`--s8`); brand colors are for chrome, not data |
