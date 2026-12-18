---
name: webapp-testing
description: Use Playwright to test local web app behavior, responsive layouts, and browser regressions. Includes a browser smoke test for the AppiumBot control panel with simulated Android events.
---

# Web app testing with Playwright

Use a fresh browser context and a controlled local fixture. Choose the visible behavior that would prove the requested change works, then interact through Playwright as the user would. Prefer role and label locators and use auto-retrying `expect()` assertions. For server-sent events, wait for the UI state shown to the user. Long-lived connections make network idle an unsuitable readiness signal.

For visual and layout changes, check a desktop and narrow viewport. Exercise keyboard navigation when changing tabs, forms, or dialogs. Capture screenshots for visual review. On failure, identify the first unmet assertion and inspect browser errors or a trace when the cause is unclear. Report the browser, viewport, and observed result.

## AppiumBot control panel

Run the bundled [panel smoke script](scripts/panel_smoke.py) from the repository root with the project's dev environment and Playwright installed.

```sh
python .agents/skills/webapp-testing/scripts/panel_smoke.py
```

If dependencies are missing, install them in the project environment with `python -m pip install -e ".[dev]" playwright`. Use `python -m playwright install chromium` for the Playwright browser, or pass `--channel chrome` or `--channel msedge` when that browser is already installed. Pass `--screenshots DIRECTORY` to save the final desktop and narrow views.

The script serves the actual Starlette panel on an ephemeral loopback port. Its in-memory keyring, temporary settings file, fake device lister, and scripted runner isolate the test from the repository's `.env`, the system keyring, ADB, and the Anthropic API. It checks the unlock redirect, skill selection, settings, and the live step and screenshot. The desktop case finishes successfully and the narrow case tests Stop.

For a targeted panel regression, adapt the fixture's injected runner or device list and add assertions around the changed behavior. Keep backend-only assertions in the existing pytest suite. To test a different web app, use that app's own startup command and test data with the same Playwright workflow.

See the Playwright guides for [locators](https://playwright.dev/python/docs/locators), [assertions](https://playwright.dev/python/docs/test-assertions), and [trace viewer](https://playwright.dev/python/docs/trace-viewer).
