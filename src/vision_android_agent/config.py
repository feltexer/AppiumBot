"""Configuration from environment variables (the CLI loads a local .env first), validated."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.resources import files

# Placeholder the model sees -> environment variable that holds the real value.
# The real values are deliberately NOT read here: the orchestrator reads them with os.getenv()
# only at the moment of typing, so secrets never live in the settings object (repr, logs,
# tracebacks).
SECRET_PLACEHOLDERS: dict[str, str] = {
    "$SECRET_LOGIN": "APP_LOGIN",
    "$SECRET_PASSWORD": "APP_PASSWORD",
}

# Not placeholders, but secrets all the same: never logged, never passed to a subprocess.
SENSITIVE_ENV: tuple[str, ...] = (*SECRET_PLACEHOLDERS.values(), "ANTHROPIC_API_KEY")

EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
TASK_SKILLS = ("custom", "login", "open-screen", "search")

DEFAULT_TASK_GOAL = (
    "Log in to the app using the provided credentials and stop on the first screen "
    "shown after a successful login."
)

# The high-resolution vision limit of current models: 2576 px on the long side.
MAX_IMAGE_EDGE = 2576


class ConfigError(ValueError):
    pass


def _str(env: Mapping[str, str], name: str, default: str | None = None) -> str | None:
    value = env.get(name)
    if value is None or not value.strip():
        return default
    return value.strip()


def _int(env: Mapping[str, str], name: str, default: int, lo: int, hi: int) -> int:
    raw = _str(env, name)
    try:
        value = int(raw) if raw is not None else default
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if not lo <= value <= hi:
        raise ConfigError(f"{name} must be in [{lo}, {hi}], got {value}")
    return value


def _float(env: Mapping[str, str], name: str, default: float, lo: float, hi: float) -> float:
    raw = _str(env, name)
    try:
        value = float(raw) if raw is not None else default
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc
    if not lo <= value <= hi:
        raise ConfigError(f"{name} must be in [{lo}, {hi}], got {value}")
    return value


def _bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = _str(env, name)
    if raw is None:
        return default
    if raw.lower() in ("1", "true", "yes", "on"):
        return True
    if raw.lower() in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{name} must be a boolean, got {raw!r}")


def _task_prompt(skill: str, goal: str | None) -> str:
    if skill == "custom":
        return goal or DEFAULT_TASK_GOAL
    if skill != "login" and goal is None:
        raise ConfigError(f"TASK_GOAL is required for the {skill} skill")

    path = files("vision_android_agent").joinpath("skills", skill, "SKILL.md")
    try:
        document = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"Could not read the bundled {skill} skill") from exc
    _, _, body = document.partition("\n---\n")
    instructions = body.strip()
    if not document.startswith("---\n") or not instructions:
        raise ConfigError(f"The bundled {skill} skill is missing its instructions")
    if goal is not None:
        instructions += f"\n\nTask details from the user:\n{goal}"
    return instructions


@dataclass(frozen=True)
class Settings:
    # ADB
    adb_path: str
    adb_serial: str | None
    adb_timeout_sec: float

    # Claude
    claude_model: str
    claude_effort: str
    claude_max_tokens: int
    claude_fallbacks: bool

    # Task and safety limits
    task_goal: str
    app_package: str | None
    max_steps: int
    max_security_violations: int
    harden_show_password: bool

    # Timing, gestures and screenshots
    action_delay_sec: float
    secret_settle_sec: float
    screenshot_max_edge: int
    swipe_duration_ms: int
    clear_field_max_chars: int

    log_level: str
    task_skill: str = "custom"

    @property
    def credentials_enabled(self) -> bool:
        return self.task_skill in ("custom", "login")

    def validate_for_run(self) -> None:
        if self.credentials_enabled and not self.app_package:
            raise ConfigError("APP_PACKAGE is required for custom and login runs")

    @classmethod
    def from_env(cls) -> Settings:
        return cls.from_mapping(os.environ)

    @classmethod
    def from_mapping(cls, env: Mapping[str, str]) -> Settings:
        """Build the settings from variable names and raw string values (blank = the default).

        The control panel validates its form through here, so the CLI and the panel share one
        set of rules. Secret variables in the mapping are ignored.
        """
        effort = (_str(env, "BOT_EFFORT") or "medium").lower()
        if effort not in EFFORT_LEVELS:
            raise ConfigError(f"BOT_EFFORT must be one of {EFFORT_LEVELS}, got {effort!r}")
        log_level = (_str(env, "LOG_LEVEL") or "INFO").upper()
        if log_level not in LOG_LEVELS:
            raise ConfigError(f"LOG_LEVEL must be one of {LOG_LEVELS}, got {log_level!r}")
        task_skill = (_str(env, "TASK_SKILL") or "custom").lower()
        if task_skill not in TASK_SKILLS:
            raise ConfigError(f"TASK_SKILL must be one of {', '.join(TASK_SKILLS)}")

        return cls(
            adb_path=_str(env, "ADB_PATH") or "adb",
            adb_serial=_str(env, "ADB_SERIAL"),
            adb_timeout_sec=_float(env, "ADB_TIMEOUT_SEC", 20.0, 1.0, 300.0),
            claude_model=_str(env, "BOT_MODEL") or "claude-sonnet-5-5",
            claude_effort=effort,
            claude_max_tokens=_int(env, "BOT_MAX_TOKENS", 16000, 1024, 64000),
            claude_fallbacks=_bool(env, "BOT_FALLBACKS", True),
            task_goal=_task_prompt(task_skill, _str(env, "TASK_GOAL")),
            task_skill=task_skill,
            app_package=_str(env, "APP_PACKAGE"),
            max_steps=_int(env, "MAX_STEPS", 30, 1, 500),
            max_security_violations=_int(env, "MAX_SECURITY_VIOLATIONS", 3, 1, 50),
            harden_show_password=_bool(env, "HARDEN_SHOW_PASSWORD", True),
            action_delay_sec=_float(env, "ACTION_DELAY_SEC", 1.5, 0.0, 30.0),
            secret_settle_sec=_float(env, "SECRET_SETTLE_SEC", 2.0, 0.0, 30.0),
            screenshot_max_edge=_int(env, "SCREENSHOT_MAX_EDGE", 1568, 320, MAX_IMAGE_EDGE),
            swipe_duration_ms=_int(env, "SWIPE_DURATION_MS", 300, 50, 5000),
            clear_field_max_chars=_int(env, "CLEAR_FIELD_MAX_CHARS", 64, 1, 512),
            log_level=log_level,
        )


def missing_secrets() -> list[str]:
    """Names of secret environment variables that are not set (values are never returned)."""
    return [env for env in SECRET_PLACEHOLDERS.values() if not os.getenv(env)]
