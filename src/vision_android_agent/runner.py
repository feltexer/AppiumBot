"""One run of the agent: device hardening, the loop, cleanup, and failures mapped to exit codes.

Shared by the CLI and the control panel. Exit codes: 0 success, 1 task not completed,
2 configuration, 3 ADB, 4 Anthropic API.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import anthropic

from vision_android_agent.adb import AdbEngine, AdbError
from vision_android_agent.agent import VisionAgent
from vision_android_agent.config import ConfigError, Settings, missing_secrets
from vision_android_agent.guard import SecretGuard
from vision_android_agent.orchestrator import EventSink, Orchestrator, RunOutcome

log = logging.getLogger("vision_android_agent")

EXIT_SUCCESS = 0
EXIT_NOT_COMPLETED = 1
EXIT_CONFIG = 2
EXIT_ADB = 3
EXIT_API = 4

# At DEBUG, httpx and the SDK log request bodies, screenshots included: keep them quiet.
NOISY_LOGGERS = ("httpx", "httpx2", "httpcore", "anthropic")


@dataclass(frozen=True)
class RunReport:
    exit_code: int
    message: str
    outcome: RunOutcome | None = None


def configure_logging(level: str, *extra_handlers: logging.Handler) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        force=True,
    )
    root = logging.getLogger()
    for handler in extra_handlers:
        root.addHandler(handler)
    for noisy in NOISY_LOGGERS:
        logging.getLogger(noisy).setLevel(logging.WARNING)


async def run_agent(
    settings: Settings,
    *,
    on_event: EventSink | None = None,
    adb: AdbEngine | None = None,
    agent: VisionAgent | None = None,
) -> RunReport:
    """Run the task once. Expected failures come back as a report, never as an exception.

    Cancelling the task stops the run; the device setting is restored all the same.
    """
    try:
        settings.validate_for_run()
    except ConfigError as exc:
        return _fail(EXIT_CONFIG, str(exc))
    if settings.credentials_enabled and (missing := missing_secrets()):
        return _fail(EXIT_CONFIG, f"Missing secret environment variables: {', '.join(missing)}")

    adb = adb or AdbEngine(settings.adb_path, settings.adb_serial, settings.adb_timeout_sec)
    agent = agent or VisionAgent(settings)
    original_show_password: str | None = None

    try:
        await adb.ensure_device()
        if settings.harden_show_password:
            # Stop Android from briefly showing typed password characters on the screenshots.
            original_show_password = await adb.get_show_password()
            await adb.set_show_password("0")

        guard = SecretGuard(
            adb, settings.app_package, credentials_enabled=settings.credentials_enabled
        )
        outcome = await Orchestrator(settings, adb, agent, guard, on_event).run()
        result = "SUCCESS" if outcome.success else "FAILED"
        message = f"{result} after {outcome.steps} steps ({outcome.reason})"
        log.info("Result: %s", message)
        return RunReport(EXIT_SUCCESS if outcome.success else EXIT_NOT_COMPLETED, message, outcome)

    except AdbError as exc:
        return _fail(EXIT_ADB, f"ADB error: {exc}")
    except anthropic.AuthenticationError:
        return _fail(
            EXIT_API,
            "Anthropic authentication failed: run `ant auth login` or set ANTHROPIC_API_KEY",
        )
    except anthropic.RateLimitError:
        return _fail(EXIT_API, "Still rate limited after the SDK's retries; try again later")
    except anthropic.APIStatusError as exc:
        return _fail(
            EXIT_API,
            f"Anthropic API error {exc.status_code} (request id {exc.request_id}): {exc.message}",
        )
    except anthropic.APIConnectionError as exc:
        return _fail(EXIT_API, f"Cannot reach the Anthropic API: {exc}")
    finally:
        if original_show_password is not None:
            try:
                await adb.set_show_password(original_show_password)
            except AdbError as exc:
                log.warning("Could not restore the show_password setting: %s", exc)
        await agent.aclose()


def _fail(exit_code: int, message: str) -> RunReport:
    log.error("%s", message)
    return RunReport(exit_code, message)
