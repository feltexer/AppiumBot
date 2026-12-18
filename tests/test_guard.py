from __future__ import annotations

import pytest

from tests.helpers import LOGIN, PASSWORD, FakeDevice
from vision_android_agent.guard import SecretGuard, SecurityViolation


@pytest.fixture
def guard(device: FakeDevice, secrets: None) -> SecretGuard:
    return SecretGuard(device, "com.example.app")


async def test_a_placeholder_becomes_the_real_value(guard: SecretGuard) -> None:
    assert await guard.resolve("$SECRET_LOGIN") == (LOGIN, "$SECRET_LOGIN")
    assert await guard.resolve("$SECRET_PASSWORD") == (PASSWORD, "$SECRET_PASSWORD")


async def test_plain_text_passes_unchanged(guard: SecretGuard) -> None:
    assert await guard.resolve("Kyiv") == ("Kyiv", None)


@pytest.mark.parametrize("text", ["pw=$SECRET_PASSWORD", "$SECRET_LOGIN ", "$SECRET_TOKEN"])
async def test_a_placeholder_must_be_the_whole_argument(guard: SecretGuard, text: str) -> None:
    with pytest.raises(SecurityViolation, match="entire text argument"):
        await guard.resolve(text)


async def test_typing_a_real_secret_is_a_leak(guard: SecretGuard) -> None:
    with pytest.raises(SecurityViolation, match="forbidden"):
        await guard.resolve(f"my password is {PASSWORD}")


async def test_a_secret_is_typed_only_into_the_target_app(
    guard: SecretGuard, device: FakeDevice
) -> None:
    device.foreground = "com.attacker.overlay"

    with pytest.raises(SecurityViolation, match="com.attacker.overlay"):
        await guard.resolve("$SECRET_PASSWORD")


async def test_an_unset_secret_is_refused(
    guard: SecretGuard, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("APP_PASSWORD")

    with pytest.raises(SecurityViolation, match="not configured"):
        await guard.resolve("$SECRET_PASSWORD")


async def test_without_app_package_it_warns_once(
    device: FakeDevice, secrets: None, caplog: pytest.LogCaptureFixture
) -> None:
    guard = SecretGuard(device, None)

    await guard.resolve("$SECRET_LOGIN")
    await guard.resolve("$SECRET_PASSWORD")

    assert caplog.text.count("APP_PACKAGE is not set") == 1


def test_short_values_are_not_leak_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_PASSWORD", "abc")  # would match too much ordinary text

    assert not SecretGuard.contains_real_secret("abc def")


def test_redact_hides_every_real_value(secrets: None) -> None:
    text = f"login={LOGIN} password={PASSWORD}"

    assert SecretGuard.redact(text) == "login=<redacted> password=<redacted>"


def test_redact_hides_the_api_key_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api-key")

    assert SecretGuard.redact("key sk-ant-api-key") == "key <redacted>"
