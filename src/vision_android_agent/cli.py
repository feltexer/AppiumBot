"""Entry point: load the configuration, run the agent once, return its exit code.

Exit codes: 0 success, 1 task not completed, 2 configuration, 3 ADB, 4 Anthropic API.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from dotenv import load_dotenv

from vision_android_agent.config import ConfigError, Settings
from vision_android_agent.runner import EXIT_CONFIG, configure_logging, run_agent


def main() -> int:
    # Variables already set in the environment win over the .env file.
    load_dotenv(Path.cwd() / ".env")
    return asyncio.run(run())


async def run() -> int:
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG

    configure_logging(settings.log_level)
    report = await run_agent(settings)
    return report.exit_code
