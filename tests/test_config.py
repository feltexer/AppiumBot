from __future__ import annotations

import pytest

from vision_android_agent.config import ConfigError, Settings, missing_secrets

ENV_NAMES = (
    "ADB_PATH", "ADB_SERIAL", "ADB_TIMEOUT_SEC", "BOT_MODEL", "BOT_EFFORT", "BOT_MAX_TOKENS",
    "BOT_FALLBACKS", "TASK_GOAL", "TASK_SKILL", "APP_PACKAGE", "MAX_STEPS",
    "MAX_SECURITY_VIOLATIONS", "HARDEN_SHOW_PASSWORD", "ACTION_DELAY_SEC",
    "SECRET_SETTLE_SEC", "SCREENSHOT_MAX_EDGE",
    "SWIPE_DURATION_MS", "CLEAR_FIELD_MAX_CHARS", "LOG_LEVEL", "APP_LOGIN", "APP_PASSWORD",
)  # fmt: skip


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def test_defaults() -> None:
    settings = Settings.from_env()

    assert settings.adb_path == "adb"
    assert settings.claude_model == "claude-sonnet-5-5"
    assert settings.claude_effort == "medium"
    assert settings.claude_fallbacks is True
    assert settings.app_package is None
    assert settings.max_steps == 30
    assert settings.screenshot_max_edge == 1568
    assert settings.swipe_duration_ms == 300
    assert settings.clear_field_max_chars == 64
    assert settings.task_skill == "custom"
    assert settings.credentials_enabled


def test_values_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_EFFORT", "HIGH")
    monkeypatch.setenv("BOT_FALLBACKS", "off")
    monkeypatch.setenv("MAX_STEPS", "12")
    monkeypatch.setenv("APP_PACKAGE", " com.example.app ")
    monkeypatch.setenv("LOG_LEVEL", "debug")

    settings = Settings.from_env()

    assert settings.claude_effort == "high"
    assert settings.claude_fallbacks is False
    assert settings.max_steps == 12
    assert settings.app_package == "com.example.app"
    assert settings.log_level == "DEBUG"


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("BOT_EFFORT", "extreme", "BOT_EFFORT must be one of"),
        ("MAX_STEPS", "many", "MAX_STEPS must be an integer"),
        ("MAX_STEPS", "0", r"MAX_STEPS must be in \[1, 500\]"),
        ("ACTION_DELAY_SEC", "soon", "ACTION_DELAY_SEC must be a number"),
        ("BOT_FALLBACKS", "maybe", "BOT_FALLBACKS must be a boolean"),
        ("SCREENSHOT_MAX_EDGE", "4000", "SCREENSHOT_MAX_EDGE must be in"),
        ("LOG_LEVEL", "chatty", "LOG_LEVEL must be one of"),
        ("TASK_SKILL", "../../.env", "TASK_SKILL must be one of"),
    ],
)
def test_invalid_values_are_rejected(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, message: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match=message):
        Settings.from_env()


def test_settings_never_hold_the_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_PASSWORD", "hunter22")

    assert "hunter22" not in repr(Settings.from_env())


def test_missing_secrets_names_the_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_LOGIN", "alice")

    assert missing_secrets() == ["APP_PASSWORD"]


def test_from_mapping_reads_only_the_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAX_STEPS", "99")

    settings = Settings.from_mapping({"MAX_STEPS": "12", "BOT_EFFORT": "", "APP_PASSWORD": "x"})

    assert settings.max_steps == 12
    assert settings.claude_effort == "medium"  # blank means the default


def test_from_mapping_validates_like_from_env() -> None:
    with pytest.raises(ConfigError, match="MAX_STEPS must be in"):
        Settings.from_mapping({"MAX_STEPS": "1000"})


def test_login_skill_uses_the_bundled_instructions() -> None:
    settings = Settings.from_mapping({"TASK_SKILL": "login"})

    assert settings.credentials_enabled
    assert "$SECRET_LOGIN" in settings.task_goal
    assert "$SECRET_PASSWORD" in settings.task_goal


@pytest.mark.parametrize("skill", ["open-screen", "search"])
def test_navigation_skills_require_task_details(skill: str) -> None:
    with pytest.raises(ConfigError, match="TASK_GOAL is required"):
        Settings.from_mapping({"TASK_SKILL": skill, "TASK_GOAL": " "})
