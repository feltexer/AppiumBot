# Vizz

[![CI](https://github.com/feltexer/vizz-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/feltexer/vizz-agent/actions/workflows/ci.yml)

**Android automation from screenshots.** Claude chooses actions from the device screen, a Python
orchestrator runs them over ADB, and the local Vizz panel shows each screenshot, tap and result.
Navigation uses screenshots and coordinates without Appium, UI trees or app-specific selectors.

![Vizz signs in, finds the red backpack and verifies it in the Android cart](docs/vizz-demo.gif)

**Recorded on Android 16.** The 14-second preview shows the bundled replay in Vizz's dark theme.
The recorded run used ADB to sign in with a test account, find the red Sauce Labs Backpack, and
verify one item in **My Cart**.

[Watch the MP4](docs/vizz-demo.mp4?raw=true) · [Sauce Labs My Demo App](https://github.com/saucelabs/my-demo-app-android)

## Try the demo

[Play the interactive demo in your browser](https://feltexer.github.io/vizz-agent/).
You can pause playback or select any recorded step to inspect its screenshot and action.

To try the same recording in the local panel, run from the repository root with Python 3.11 or later.

```sh
python -m pip install ".[panel]"
vision-android-agent-panel
```

Open the panel using the terminal link and select **Try demo** in **Device screen**. The replay
works entirely locally with the bundled recording. Open a step thumbnail to inspect the screen
and tap marker, or use **Stop** to interrupt playback.

## Run a search with Claude

1. Install [Android platform-tools](https://developer.android.com/tools/releases/platform-tools)
   and confirm your emulator or device appears as `device` in `adb devices`.
2. Authenticate with `ant auth login` or set `ANTHROPIC_API_KEY` in `.env` or the panel's
   **Credentials** tab.
3. Open Android Settings on the device. Run `adb shell am start -a android.settings.SETTINGS`
   to open it from the terminal.
4. Choose **Search in app** in the panel, enter
   `Search for font size and stop when the Font size result appears.`, then select **Run**.

For the CLI, install with `python -m pip install .`, set the following values in `.env`, and run
`vision-android-agent`. The search skill runs without app account credentials.

```dotenv
TASK_SKILL=search
TASK_GOAL=Search for font size and stop when the Font size result appears.
```

Use the panel's **Device** picker or set `ADB_SERIAL` if you have multiple devices. See
[.env.example](.env.example) for settings and
[architecture](docs/architecture.md#8-configuration) for configuration details.

### Task skills

| Skill | What it does | Task goal |
|---|---|---|
| `custom` | Runs a free-form task. The default task is to sign in. | Optional |
| `login` | Signs in and stops on a screen that confirms it. | Optional description of the signed-in screen |
| `open-screen` | Opens a specific screen and stops there. | Required, e.g. `Open Settings > Notifications` |
| `search` | Searches inside the app and stops on the results screen. | Required, e.g. `Search for font size` |

Use `APP_PACKAGE`, `APP_LOGIN` and `APP_PASSWORD` for `custom` and `login` runs. The bundled
workflows live in [skills](src/vision_android_agent/skills).

## How it works

1. Vizz captures a screenshot over ADB, resizes it and sends it to Claude with the task.
2. Claude chooses one action such as tap, swipe, type, clear a field, press Back or Enter, finish
   the task or report a blocked state.
3. The orchestrator validates the action, maps screenshot coordinates to device pixels and
   executes it. Claude gets the result and the next screenshot, including after a failed action.

The CLI and Starlette panel share the same async runner. The panel streams screenshots, actions
and results as server-sent events. See the [architecture and threat model](docs/architecture.md)
for the tool schemas, model settings and module layout.

## Credentials and screenshots

Claude asks to type credentials using `$SECRET_LOGIN` and `$SECRET_PASSWORD`. Vizz resolves each
placeholder locally after checking that the configured `APP_PACKAGE` has the focus. It sends
the value to ADB over stdin and redacts secret values from text logs and tool results.

**Screenshots go to the Claude API in live runs.** They can contain details displayed by the app,
including the login after typing. The device's brief password-character preview is disabled
for a run by default. See the [residual risks](docs/architecture.md#44-residual-risks) for details.

The panel listens on loopback and unlocks through the terminal link. Credential fields are
write-only. **Remember** uses the system keyring, and **Save to .env** writes settings.

## Development

```sh
python -m pip install ".[dev]"
ruff check .
mypy
pytest
```

The test suite runs offline with a fake device, a stubbed Claude client and an in-memory keyring.
The [Playwright smoke check](docs/architecture.md#101-control-panel-browser-checks) covers the demo
and a scripted live-panel session at desktop and mobile widths.

The recording verifies the Android screenshot and ADB action path on the Android 16 emulator.
An end-to-end run with Claude making the decisions is pending. Other
[known limitations](docs/architecture.md#11-known-limitations-and-backlog) include ASCII-only text
input, screenshot visibility of usernames and no OTP support.
