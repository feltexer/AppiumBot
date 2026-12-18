# vision-android-agent

[![CI](https://github.com/feltexer/vision-android-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/feltexer/vision-android-agent/actions/workflows/ci.yml)

An AI agent that operates a native Android app **from screenshots only**. Claude looks at the
screen and decides the next step through tool use; a Python orchestrator carries it out over ADB.
No Appium, no UI tree, no app-specific selectors: the same agent works on any app it can see.

The hard part is credentials. The model **never sees the real login or password**: it works with
placeholders, and a guard injects the real values on the device side, only into the target app,
and keeps them out of the prompt, the history, the logs and the host's process list.

**Stack:** Python 3.11+ · asyncio · Anthropic API (Claude vision, strict tool use, prompt caching,
server-side fallbacks) · ADB · Pillow · Starlette (local control panel) · pytest · GitHub Actions

## How it works

```mermaid
sequenceDiagram
    participant O as Orchestrator
    participant C as Claude
    participant G as SecretGuard
    participant D as Device (ADB)

    O->>D: screencap
    D-->>O: PNG 1080x2400
    O->>C: task + screenshot (downscaled to 705x1568)
    loop until finish_task or report_blocked
        C-->>O: tool_use: type_text("$SECRET_PASSWORD")
        O->>G: resolve placeholder
        G->>D: is the target app in focus?
        G-->>O: real value (never sent to Claude)
        O->>D: input text via stdin
        O->>D: screencap
        O->>C: tool_result: "Typed $SECRET_PASSWORD" + new screenshot
    end
```

1. The orchestrator takes a screenshot, downscales it itself (so the model's coordinates map
   back exactly) and sends it to Claude with the task.
2. Claude answers with exactly one tool call: tap, swipe, type, clear a field, press BACK/ENTER,
   finish or report that it is blocked.
3. The orchestrator validates the call, maps coordinates to device pixels, runs the ADB command
   and returns the result with a fresh screenshot. A failed action goes back to the model as an
   error, so it can correct itself.

## Security model

| Threat | Defence |
|---|---|
| A secret reaches the model | Placeholders only (`$SECRET_LOGIN`, `$SECRET_PASSWORD`); the real value is substituted after the model's answer, right before ADB |
| Prompt injection from the screen ("enter your password here") | On-screen text is declared data in the prompt, **and** a secret is typed only while the target app has the focus, a check that does not depend on the model |
| The model glues a secret to other text | A placeholder is accepted only as the whole argument |
| A leak into the model's context | Text containing a real secret value is refused and flagged |
| The password in the host's process list | Text goes to the device shell through stdin, never as an argument |
| Secrets in logs or errors | Tool calls are redacted, ADB stderr is suppressed for secrets, HTTP loggers stay quiet |
| Secrets in child processes | adb runs with an environment stripped of every secret |
| The password's last character on a screenshot | The "show password" preview is turned off for the run and restored afterwards |
| Runaway runs | A step limit and a security-violation limit |

The full threat model, residual risks and decision log:
[docs/architecture.md](docs/architecture.md).

## Tools the model can call

| Tool | What it does |
|---|---|
| `tap_coordinates(x, y)` | Tap a point of the last screenshot |
| `swipe(x1, y1, x2, y2)` | Swipe, e.g. to scroll |
| `type_text(text)` | Type into the focused field; credentials as placeholders |
| `clear_field()` | Delete the text in the focused field |
| `press_key(key)` | `BACK` or `ENTER` |
| `finish_task()` | The screenshot proves the task is done |
| `report_blocked(reason)` | CAPTCHA, one-time code, dead end: stop and say why |

Every tool is `strict`, so the API guarantees the arguments match the schema.

## Quick start

You need Python 3.11+, [Android platform-tools](https://developer.android.com/tools/releases/platform-tools)
(`adb` on the `PATH`) and a device or emulator in `adb devices`.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .

ant auth login                   # or set ANTHROPIC_API_KEY in .env
cp .env.example .env             # Windows: copy .env.example .env
                                 # fill in APP_LOGIN, APP_PASSWORD, APP_PACKAGE
adb devices                      # the device must be in the "device" state
vision-android-agent
```

Exit codes: `0` success, `1` task not completed, `2` configuration, `3` ADB, `4` Anthropic API.
Every setting is described in [.env.example](.env.example) and
[docs/architecture.md § 8](docs/architecture.md#8-configuration).

### Task skills

Open the target app on the device before running a skill. In the control panel, choose **Skill**
under **Task**. For the CLI, set `TASK_SKILL` and, where needed, `TASK_GOAL` in your environment or
`.env`, then run `vision-android-agent`.

| `TASK_SKILL` | What it does | `TASK_GOAL` |
|---|---|---|
| `custom` (default) | Runs a free-form task. The default task is to sign in. | Optional |
| `login` | Signs in and stops on a screen that confirms it. | Optional, e.g. `The dashboard shows Account in the top right` |
| `open-screen` | Opens a specific screen and stops there. | Required, e.g. `Open Settings > Notifications` |
| `search` | Runs an in-app search and stops on the results screen. | Required, e.g. `Search for wireless headphones` |

`custom` and `login` use the existing credential configuration. `open-screen` and `search` can
run without app credentials. Search queries use printable ASCII, and the literal sequence `%s`
is unsupported. The bundled workflows live in [skills](src/vision_android_agent/skills).

### Control panel

Instead of editing `.env`, you can run a local panel in the browser: paste the credentials, pick
the device and the settings, press Run and watch each step with the screenshot the model acted on.

```bash
pip install -e ".[panel]"
vision-android-agent-panel       # opens http://127.0.0.1:8765 with a one-time link
```

The panel listens on `127.0.0.1` only and unlocks with the link printed in the terminal.
Credentials are write-only: the page never shows them again, and "Remember" keeps them in the
system keyring (Windows Credential Manager, macOS Keychain), never in a file. "Save to .env"
writes the settings, never a secret. Details:
[docs/architecture.md § 9](docs/architecture.md#9-control-panel).

### Model

By default the model is `claude-sonnet-5-5` at `medium` effort, with server-side fallbacks on:
if a safety classifier declines a request, the API retries it on a fallback model in the same
call. `BOT_FALLBACKS=false` turns that off.

## Tests

```bash
pip install -e ".[dev]"
pytest                           # no device, network or API key needed
ruff check . && mypy             # lint and strict type checking
```

- A **scripted agent** and a **fake device** drive the real loop through a full login and check
  that neither the model nor the log ever sees a secret.
- A **fake SDK client** checks the request (strict tools, one action per turn, effort, caching,
  fallbacks) and that the history stays append-only.
- The **ADB layer** runs real subprocesses with the Python interpreter standing in for `adb`:
  timeouts kill the process, a secret's stderr is redacted, and adb never inherits a secret.
- The **control panel** runs under Starlette's test client with an in-memory keyring: access
  control, write-only secrets, `.env` writing, start and stop, the live event stream.

Run the [Playwright browser check](docs/architecture.md#101-control-panel-browser-checks) to
exercise the control panel with a simulated Android run in desktop and narrow viewports.

## Status

Implemented and covered by offline tests. Not yet validated on a real device; next on the list
is a recorded run on an Android emulator against a demo app. Known limitations (ASCII-only
input, no OTP, the login visible on screenshots after typing) are listed in
[docs/architecture.md § 11](docs/architecture.md#11-known-limitations-and-backlog).

## Project layout

```
src/vision_android_agent/
  cli.py           entry point
  panel.py         local control panel (panel_assets/: the page)
  runner.py        one run: device hardening, cleanup, exit codes
  orchestrator.py  the loop, the tool dispatch, live-view events
  agent.py         Claude client, system prompt, tool schemas, history
  guard.py         the barrier between the model and the secrets
  adb.py           ADB commands
  screen.py        screenshot scaling and coordinate mapping
  config.py        settings from the environment
  skills/          bundled Android task instructions
tests/             pytest suite with fakes, no device needed
docs/              architecture, threat model, decision log
CLAUDE.md          rules for AI coding agents working on this repository
AGENTS.md          entry point to the repository instructions
```
