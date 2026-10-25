"""Загрузка и валидация конфигурации из .env / переменных окружения."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

# Плейсхолдер, который видит модель -> имя переменной окружения с реальным значением.
# Реальные значения здесь намеренно НЕ читаются: оркестратор достаёт их через os.getenv()
# только в момент ввода, чтобы секреты не жили в объекте настроек (repr, логи, трейсбеки).
SECRET_PLACEHOLDERS: dict[str, str] = {
    "$SECRET_LOGIN": "APP_LOGIN",
    "$SECRET_PASSWORD": "APP_PASSWORD",
}

EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")

# Потолок high-res vision у текущих моделей: 2576 px по длинной стороне.
MAX_IMAGE_EDGE = 2576


class ConfigError(ValueError):
    pass


def _str(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return value.strip()


def _int(name: str, default: int, lo: int, hi: int) -> int:
    raw = _str(name)
    try:
        value = int(raw) if raw is not None else default
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if not lo <= value <= hi:
        raise ConfigError(f"{name} must be in [{lo}, {hi}], got {value}")
    return value


def _float(name: str, default: float, lo: float, hi: float) -> float:
    raw = _str(name)
    try:
        value = float(raw) if raw is not None else default
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc
    if not lo <= value <= hi:
        raise ConfigError(f"{name} must be in [{lo}, {hi}], got {value}")
    return value


def _bool(name: str, default: bool) -> bool:
    raw = _str(name)
    if raw is None:
        return default
    if raw.lower() in ("1", "true", "yes", "on"):
        return True
    if raw.lower() in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{name} must be a boolean, got {raw!r}")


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

    # Задача и защитные барьеры
    task_goal: str
    app_package: str | None
    max_steps: int
    max_security_violations: int
    harden_show_password: bool

    # Тайминги и картинка
    action_delay_sec: float
    secret_settle_sec: float
    screenshot_max_edge: int

    log_level: str

    @classmethod
    def from_env(cls) -> Settings:
        effort = _str("BOT_EFFORT", "medium").lower()
        if effort not in EFFORT_LEVELS:
            raise ConfigError(f"BOT_EFFORT must be one of {EFFORT_LEVELS}, got {effort!r}")

        return cls(
            adb_path=_str("ADB_PATH", "adb"),
            adb_serial=_str("ADB_SERIAL"),
            adb_timeout_sec=_float("ADB_TIMEOUT_SEC", 20.0, 1.0, 300.0),
            # Claude 3.5 Sonnet выведен из эксплуатации (2025-10-28) — используем актуальный Sonnet.
            claude_model=_str("BOT_MODEL", "claude-sonnet-5-5"),
            claude_effort=effort,
            claude_max_tokens=_int("BOT_MAX_TOKENS", 16000, 1024, 64000),
            claude_fallbacks=_bool("BOT_FALLBACKS", True),
            task_goal=_str(
                "TASK_GOAL",
                "Log in to the app using the provided credentials and stop on the first screen "
                "shown after a successful login.",
            ),
            app_package=_str("APP_PACKAGE"),
            max_steps=_int("MAX_STEPS", 30, 1, 500),
            max_security_violations=_int("MAX_SECURITY_VIOLATIONS", 3, 1, 50),
            harden_show_password=_bool("HARDEN_SHOW_PASSWORD", True),
            action_delay_sec=_float("ACTION_DELAY_SEC", 1.5, 0.0, 30.0),
            secret_settle_sec=_float("SECRET_SETTLE_SEC", 2.0, 0.0, 30.0),
            screenshot_max_edge=_int("SCREENSHOT_MAX_EDGE", 1568, 320, MAX_IMAGE_EDGE),
            log_level=_str("LOG_LEVEL", "INFO").upper(),
        )


def missing_secrets() -> list[str]:
    """Имена переменных окружения с секретами, которые не заданы (значения не возвращаются)."""
    return [env for env in SECRET_PLACEHOLDERS.values() if not os.getenv(env)]
