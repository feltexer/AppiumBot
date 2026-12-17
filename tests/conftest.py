from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from tests.helpers import BASE_SETTINGS, LOGIN, PASSWORD, FakeDevice
from vision_android_agent.config import Settings


@pytest.fixture
def secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_LOGIN", LOGIN)
    monkeypatch.setenv("APP_PASSWORD", PASSWORD)


@pytest.fixture
def make_settings() -> Callable[..., Settings]:
    def factory(**overrides: Any) -> Settings:
        return replace(BASE_SETTINGS, **overrides)

    return factory


@pytest.fixture
def device() -> FakeDevice:
    return FakeDevice()
