"""One run end to end with a fake device and a scripted agent: exit codes and device cleanup."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest

from tests.helpers import FakeDevice
from tests.test_orchestrator import ScriptedAgent, call
from vision_android_agent.adb import AdbError
from vision_android_agent.agent import AgentTurn
from vision_android_agent.config import Settings
from vision_android_agent.runner import RunReport, run_agent

SettingsFactory = Callable[..., Settings]


class ClosingAgent(ScriptedAgent):
    def __init__(self, *turns: AgentTurn) -> None:
        super().__init__(*turns)
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class HangingAgent(ClosingAgent):
    """Waits forever for the model, like a slow API call."""

    def __init__(self) -> None:
        super().__init__()
        self.waiting = asyncio.Event()

    async def next_action(self) -> AgentTurn:
        self.waiting.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


async def start(settings: Settings, device: Any, agent: Any) -> RunReport:
    return await run_agent(settings, adb=device, agent=agent)


async def test_success_restores_the_device_setting(
    device: FakeDevice, make_settings: SettingsFactory, secrets: None
) -> None:
    agent = ClosingAgent(call("press_key", key="BACK"), call("finish_task"))

    report = await start(make_settings(), device, agent)

    assert report.exit_code == 0
    assert report.outcome is not None and report.outcome.success
    assert report.message == "SUCCESS after 2 steps (the agent reported the task as complete)"
    assert device.show_password == "1"
    assert agent.closed


async def test_a_task_not_completed_is_exit_code_1(
    device: FakeDevice, make_settings: SettingsFactory, secrets: None
) -> None:
    agent = ClosingAgent(call("report_blocked", reason="CAPTCHA"))

    report = await start(make_settings(), device, agent)

    assert report.exit_code == 1
    assert report.message == "FAILED after 1 steps (blocked: CAPTCHA)"


async def test_missing_secrets_are_exit_code_2(
    device: FakeDevice, make_settings: SettingsFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("APP_LOGIN", raising=False)
    monkeypatch.delenv("APP_PASSWORD", raising=False)

    report = await start(make_settings(), device, ClosingAgent())

    assert report.exit_code == 2
    assert "APP_LOGIN, APP_PASSWORD" in report.message


@pytest.mark.parametrize("skill", ["custom", "login"])
async def test_credential_runs_need_app_package(
    device: FakeDevice, secrets: None, skill: str
) -> None:
    report = await start(Settings.from_mapping({"TASK_SKILL": skill}), device, ClosingAgent())

    assert report.exit_code == 2
    assert "APP_PACKAGE is required" in report.message
    assert device.calls == []


@pytest.mark.parametrize("has_secrets", [False, True])
async def test_search_runs_without_credentials_and_blocks_placeholder_use(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch, has_secrets: bool
) -> None:
    for name in ("APP_LOGIN", "APP_PASSWORD"):
        if has_secrets:
            monkeypatch.setenv(name, "unused-secret")
        else:
            monkeypatch.delenv(name, raising=False)
    goal = "Search for blue shoes"
    settings = Settings.from_mapping(
        {"TASK_SKILL": "search", "TASK_GOAL": goal, "ACTION_DELAY_SEC": "0"}
    )
    agent = ClosingAgent(
        call("type_text", text="$SECRET_PASSWORD"),
        call("type_text", text="blue shoes"),
        call("finish_task"),
    )

    report = await start(settings, device, agent)

    assert report.exit_code == 0
    assert agent.task is not None and agent.task.startswith("# Search the app")
    assert agent.task.endswith(goal)
    assert agent.results[0] == (
        "Refused by security policy: credential input is disabled for this skill",
        True,
    )
    assert device.calls == [("text", "blue shoes", False)]


async def test_an_adb_failure_is_exit_code_3(
    device: FakeDevice, make_settings: SettingsFactory, secrets: None
) -> None:
    async def offline() -> None:
        raise AdbError("device is not ready (state: 'offline')")

    device.ensure_device = offline  # type: ignore[method-assign]
    agent = ClosingAgent()

    report = await start(make_settings(), device, agent)

    assert report == RunReport(3, "ADB error: device is not ready (state: 'offline')")
    assert agent.closed


async def test_cancelling_a_run_still_restores_the_device(
    device: FakeDevice, make_settings: SettingsFactory, secrets: None
) -> None:
    agent = HangingAgent()
    task = asyncio.create_task(start(make_settings(), device, agent))
    await agent.waiting.wait()
    assert device.show_password == "0"  # hardened for the run

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert device.show_password == "1"
    assert agent.closed
