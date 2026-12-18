# vision-android-agent: rules for Claude Code

The agent operates a native Android app from screenshots only: Claude sees the screen and calls tools, a Python orchestrator performs the actions through ADB. Details: [docs/architecture.md](docs/architecture.md).

## Architecture

- **Stack:** Python 3.11+, `asyncio`, ADB through `asyncio.create_subprocess_exec`, Anthropic SDK (`AsyncAnthropic`), Pillow. The control panel (optional extra `[panel]`): Starlette, uvicorn, keyring, plain HTML/CSS/JS with no build step and no CDN.
- **Forbidden:** Appium, UIAutomator, Selenium. The device is reached only through the ADB CLI: `adb shell ...`, `adb exec-out screencap -p`, `adb get-state`.
- **Vision first:** navigation by screenshots only (PNG → base64 → Claude vision). No XML dumps, no `uiautomator dump`. One exception: `dumpsys window`, used only by the security barrier (which package has the focus), never for navigation.
- **Modules** (in `src/vision_android_agent/`, dependencies point one way):
  - `screen.py`: screenshot downscaling and coordinate mapping;
  - `adb.py`: ADB commands, no agent logic;
  - `agent.py`: Claude client, `SYSTEM_PROMPT`, `TOOLS`, conversation history;
  - `guard.py`: `SecretGuard`;
  - `orchestrator.py`: the loop, the tool dispatch, live-view events (`RunEvent`);
  - `runner.py`: one run (device hardening, the loop, cleanup, failures → exit codes), shared by the CLI and the panel;
  - `config.py`: environment variables, validation (`Settings.from_mapping()`), `SECRET_PLACEHOLDERS`, `SENSITIVE_ENV`;
  - `cli.py`: entry point;
  - `panel.py` + `panel_assets/`: the local control panel (`vision-android-agent-panel`).

## Zero trust (critical)

1. **Secrets** are never hard-coded. The SDK reads `ANTHROPIC_API_KEY` or an `ant auth login` profile; the login and password come from `APP_LOGIN` / `APP_PASSWORD`. `Settings` holds no secrets: a value is read with `os.getenv()` only at the moment of typing.
2. **Placeholders:** the system prompt tells the model to pass exactly `$SECRET_LOGIN` / `$SECRET_PASSWORD` to `type_text`. A new secret = one line in `SECRET_PLACEHOLDERS` + one line in the `<credentials>` block of the prompt.
3. **Interception:** `SecretGuard.resolve()` swaps the placeholder for the value right before `input text` and:
   - accepts a placeholder only as the whole argument;
   - types a secret only while `APP_PACKAGE` has the focus;
   - refuses text that contains a real secret value (a sign of a leak into the model's context).
4. **To ADB:** a secret goes to the device shell through **stdin**, not as an argument, so it never shows in the host's process list.
5. **Child processes:** they get the environment without `SENSITIVE_ENV` (`adb.child_environment()`): the adb server daemon would otherwise keep a copy. The panel opens the browser before it loads `.env` and the keyring.
6. **Logging:** never print or log commands or values that hold secrets. Tool calls are logged through `SecretGuard.redact()`; for secrets, ADB's stderr becomes `<redacted>`; escaping errors never quote the text. The model gets only the placeholder back in its `tool_result`. Keep the `httpx` / `httpx2` / `httpcore` / `anthropic` loggers at `WARNING`, or request bodies with screenshots end up in the log. `SecretGuard.redact()` covers every `SENSITIVE_ENV` value, the API key included.
7. **Control panel:**
   - listens on `127.0.0.1` only, never a configurable host; the Host header must be `127.0.0.1` or `localhost`;
   - the API needs the one-time link printed at start (token → HttpOnly, SameSite=Strict cookie); state-changing requests must be same-origin `application/json`; no CORS headers, ever;
   - secrets are write-only: no response, event or log line carries a value, only names and flags. They go into `os.environ` (where `SecretGuard` reads them); "remember" means the system keyring, never a file. "Save to .env" writes settings only;
   - everything sent to the page goes through `SecretGuard.redact()`; the page inserts server text with `textContent` only; the CSP allows no inline script or style;
   - no changes to secrets or settings while a run is in progress; stopping cancels the run task, and `run_agent()` restores the device on the way out.
8. **A new sensitive variable** that is not a placeholder (a token, say) goes into `SENSITIVE_ENV`: redaction, child-process scrubbing and the panel then cover it.

## Style and review

- Loop I/O (ADB, network) is async. Subprocesses only through `asyncio.create_subprocess_exec` with an argument list; never `create_subprocess_shell` (shell injection, secret on the command line). CPU work (Pillow) goes to `asyncio.to_thread`.
- ADB errors: every command has the `ADB_TIMEOUT_SEC` timeout (the process is killed when it expires), a non-zero exit raises `AdbError`. The program fails with a clear log line and exit code, never hangs.
- Exit codes: `0` success, `1` task not completed, `2` configuration, `3` ADB, `4` Anthropic API.
- A failed action does not stop the loop: it goes back to the model as a `tool_result` with `is_error: true`.
- The conversation history is append-only: never remove or change earlier messages (prompt cache and thinking blocks).
- Screenshots are downscaled on our side (`SCREENSHOT_MAX_EDGE`) and coordinates are mapped back through `ScreenFrame.to_device()`.
- `input text` supports printable ASCII only.
- Model variables use the `BOT_` prefix (`BOT_MODEL`, `BOT_EFFORT`, ...), not `CLAUDE_*`: Claude Code sets those itself.
- Tests: `pytest` with the fakes in `tests/helpers.py`; no test may need a device, a network or an API key. Panel tests use Starlette's `TestClient` and an in-memory keyring: never the real keyring or the repository's `.env`.
- A new setting in `Settings` needs a `Field` in `panel.FIELDS` (a test checks it).
