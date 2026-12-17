"""Entry point: load the configuration, prepare the device, run the agent, map errors to exit codes.

Exit codes: 0 success, 1 task not completed, 2 configuration, 3 ADB, 4 Anthropic API.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

import anthropic
from dotenv import load_dotenv

from vision_android_agent.adb import AdbEngine, AdbError
from vision_android_agent.agent import VisionAgent
from vision_android_agent.config import ConfigError, Settings, missing_secrets
from vision_android_agent.guard import SecretGuard
from vision_android_agent.orchestrator import Orchestrator

log = logging.getLogger("vision_android_agent")


def main() -> int:
    # Variables already set in the environment win over the .env file.
    load_dotenv(Path.cwd() / ".env")
    return asyncio.run(run())


async def run() -> int:
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # At DEBUG, httpx and the SDK log request bodies, screenshots included: keep them quiet.
    for noisy in ("httpx", "httpx2", "httpcore", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if missing := missing_secrets():
        log.error("Missing secret environment variables: %s", ", ".join(missing))
        return 2

    adb = AdbEngine(settings.adb_path, settings.adb_serial, settings.adb_timeout_sec)
    agent = VisionAgent(settings)
    original_show_password: str | None = None

    try:
        await adb.ensure_device()
        if settings.harden_show_password:
            # Stop Android from briefly showing typed password characters on the screenshots.
            original_show_password = await adb.get_show_password()
            await adb.set_show_password("0")

        guard = SecretGuard(adb, settings.app_package)
        outcome = await Orchestrator(settings, adb, agent, guard).run()
        log.info(
            "Result: %s after %d steps (%s)",
            "SUCCESS" if outcome.success else "FAILED",
            outcome.steps,
            outcome.reason,
        )
        return 0 if outcome.success else 1

    except AdbError as exc:
        log.error("ADB error: %s", exc)
        return 3
    except anthropic.AuthenticationError:
        log.error("Anthropic authentication failed: run `ant auth login` or set ANTHROPIC_API_KEY")
        return 4
    except anthropic.RateLimitError:
        log.error("Still rate limited after the SDK's retries; try again later")
        return 4
    except anthropic.APIStatusError as exc:
        log.error(
            "Anthropic API error %s (request id %s): %s",
            exc.status_code,
            exc.request_id,
            exc.message,
        )
        return 4
    except anthropic.APIConnectionError as exc:
        log.error("Cannot reach the Anthropic API: %s", exc)
        return 4
    finally:
        if original_show_password is not None:
            try:
                await adb.set_show_password(original_show_password)
            except AdbError as exc:
                log.warning("Could not restore the show_password setting: %s", exc)
        await agent.aclose()
