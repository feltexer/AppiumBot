"""The orchestrator with a scripted agent and a fake device: the whole loop, no model, no adb."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import Any

import pytest

from tests.helpers import LOGIN, PASSWORD, FakeDevice
from vision_android_agent.agent import AgentTurn, ToolCall
from vision_android_agent.config import Settings
from vision_android_agent.guard import SecretGuard
from vision_android_agent.orchestrator import (
    ActionEvent,
    Orchestrator,
    ResultEvent,
    RunEvent,
    RunOutcome,
    ScreenEvent,
)
from vision_android_agent.screen import ScreenFrame

_ids = itertools.count(1)


def call(name: str, **arguments: Any) -> AgentTurn:
    return AgentTurn("tool_use", ToolCall(f"toolu_{next(_ids)}", name, arguments), "")


class ScriptedAgent:
    """Plays back prepared turns and records what the orchestrator answers."""

    def __init__(self, *turns: AgentTurn) -> None:
        self.turns = list(turns)
        self.task: str | None = None
        self.results: list[tuple[str, bool]] = []  # (summary, is_error)

    def start(self, task: str, frame: ScreenFrame) -> None:
        self.task = task

    async def next_action(self) -> AgentTurn:
        return self.turns.pop(0)

    def add_tool_result(
        self, tool_use_id: str, summary: str, frame: ScreenFrame, *, is_error: bool = False
    ) -> None:
        self.results.append((summary, is_error))


async def run(
    device: FakeDevice,
    settings: Settings,
    *turns: AgentTurn,
    on_event: Callable[[RunEvent], None] | None = None,
) -> tuple[RunOutcome, ScriptedAgent]:
    agent = ScriptedAgent(*turns)
    guard = SecretGuard(device, settings.app_package)
    orchestrator = Orchestrator(settings, device, agent, guard, on_event)  # type: ignore[arg-type]
    return await orchestrator.run(), agent


SettingsFactory = Callable[..., Settings]


async def test_a_login_never_shows_the_model_a_secret(
    device: FakeDevice,
    make_settings: SettingsFactory,
    secrets: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")

    outcome, agent = await run(
        device,
        make_settings(),
        call("tap_coordinates", x=353, y=784),
        call("type_text", text="$SECRET_LOGIN"),
        call("type_text", text="pw=$SECRET_PASSWORD"),  # refused: not the whole argument
        call("type_text", text="$SECRET_PASSWORD"),
        call("press_key", key="ENTER"),
        call("finish_task"),
    )

    assert outcome == RunOutcome(True, 6, "the agent reported the task as complete")
    assert device.calls == [
        ("tap", 541, 1200),  # 705x1568 screenshot coordinates -> 1080x2400 device pixels
        ("text", LOGIN, True),
        ("text", PASSWORD, True),
        ("keys", "KEYCODE_ENTER"),
    ]
    assert agent.results[2] == (
        "Refused by security policy: a credential placeholder must be the entire text argument; "
        "allowed placeholders: $SECRET_LOGIN, $SECRET_PASSWORD",
        True,
    )
    everything_the_model_saw = repr(agent.results)
    assert LOGIN not in everything_the_model_saw
    assert PASSWORD not in everything_the_model_saw
    assert LOGIN not in caplog.text
    assert PASSWORD not in caplog.text


async def test_a_secret_is_not_typed_into_another_app(
    device: FakeDevice, make_settings: SettingsFactory, secrets: None
) -> None:
    device.foreground = "com.attacker.overlay"

    outcome, agent = await run(
        device,
        make_settings(),
        call("type_text", text="$SECRET_PASSWORD"),
        call("report_blocked", reason="the login form is not on screen"),
    )

    assert device.calls == []
    assert agent.results[0][1] is True
    assert outcome == RunOutcome(False, 2, "blocked: the login form is not on screen")


async def test_a_leaked_secret_is_refused_and_never_logged(
    device: FakeDevice,
    make_settings: SettingsFactory,
    secrets: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")

    outcome, agent = await run(
        device,
        make_settings(),
        call("type_text", text=PASSWORD),
        call("finish_task"),
    )

    assert device.calls == []
    assert agent.results == [
        (
            "Refused by security policy: typing real credential values is forbidden; "
            "use the placeholders",
            True,
        )
    ]
    assert PASSWORD not in caplog.text
    assert outcome.success


async def test_repeated_violations_abort_the_run(
    device: FakeDevice, make_settings: SettingsFactory, secrets: None
) -> None:
    turns = [call("type_text", text="x$SECRET_LOGIN") for _ in range(3)]

    outcome, _ = await run(device, make_settings(max_security_violations=3), *turns)

    assert outcome == RunOutcome(False, 3, "aborted after 3 security violations")


async def test_swipe_maps_both_points_and_uses_the_configured_duration(
    device: FakeDevice, make_settings: SettingsFactory
) -> None:
    await run(
        device,
        make_settings(swipe_duration_ms=450),
        call("swipe", x1=352, y1=1200, x2=352, y2=400),
        call("finish_task"),
    )

    assert device.calls == [("swipe", 540, 1837, 540, 613, 450)]


async def test_clear_field_moves_to_the_end_and_deletes(
    device: FakeDevice, make_settings: SettingsFactory
) -> None:
    await run(
        device,
        make_settings(clear_field_max_chars=3),
        call("clear_field"),
        call("finish_task"),
    )

    assert device.calls == [
        ("keys", "KEYCODE_MOVE_END", "KEYCODE_DEL", "KEYCODE_DEL", "KEYCODE_DEL")
    ]


async def test_a_failed_action_is_reported_to_the_model_and_the_run_goes_on(
    device: FakeDevice, make_settings: SettingsFactory
) -> None:
    outcome, agent = await run(
        device,
        make_settings(),
        call("tap_coordinates", x=5000, y=10),  # outside the screenshot
        call("press_key", key="HOME"),  # not allowed
        call("press_key", key="BACK"),
        call("finish_task"),
    )

    assert outcome.success
    assert agent.results[0][0].startswith("Action failed: coordinates (5000, 10) are outside")
    assert agent.results[1][0].startswith("Action failed: unsupported key 'HOME'")
    assert agent.results[2] == ("Pressed BACK.", False)
    assert device.calls == [("keys", "KEYCODE_BACK")]


async def test_text_without_a_tool_call_ends_the_run(
    device: FakeDevice, make_settings: SettingsFactory
) -> None:
    outcome, _ = await run(device, make_settings(), AgentTurn("end_turn", None, "I am stuck."))

    assert outcome == RunOutcome(False, 1, "stopped without an action: I am stuck.")


async def test_a_refusal_ends_the_run(device: FakeDevice, make_settings: SettingsFactory) -> None:
    outcome, _ = await run(device, make_settings(), AgentTurn("refusal", None, "", "cyber"))

    assert outcome == RunOutcome(False, 1, "Claude declined the request: cyber")


async def test_the_step_limit_ends_the_run(
    device: FakeDevice, make_settings: SettingsFactory
) -> None:
    turns = [call("tap_coordinates", x=10, y=10) for _ in range(2)]

    outcome, _ = await run(device, make_settings(max_steps=2), *turns)

    assert outcome == RunOutcome(False, 2, "step limit (2) reached")


async def test_events_follow_the_run_without_a_secret(
    device: FakeDevice, make_settings: SettingsFactory, secrets: None
) -> None:
    events: list[RunEvent] = []

    await run(
        device,
        make_settings(),
        AgentTurn("tool_use", ToolCall("toolu_a", "tap_coordinates", {"x": 353, "y": 784}), "Tap."),
        call("swipe", x1=352, y1=1200, x2=352, y2=400),
        call("type_text", text=PASSWORD),  # a leak: refused, and redacted in the events
        call("finish_task"),
        on_event=events.append,
    )

    kinds = [type(event).__name__ for event in events]
    assert kinds == [
        "ScreenEvent",
        *["ActionEvent", "ResultEvent", "ScreenEvent"] * 3,
        "ActionEvent",
    ]
    screen = events[0]
    assert isinstance(screen, ScreenEvent)
    assert (screen.frame.width, screen.frame.height) == (705, 1568)
    tap, swipe = events[1], events[4]
    assert tap == ActionEvent(1, 30, "tap_coordinates(x=353, y=784)", ((353, 784),), "Tap.")
    assert isinstance(swipe, ActionEvent)
    assert swipe.points == ((352, 1200), (352, 400))
    leak = events[8]
    assert isinstance(leak, ResultEvent) and leak.is_error
    assert PASSWORD not in repr(events)


async def test_a_failing_listener_does_not_stop_the_run(
    device: FakeDevice, make_settings: SettingsFactory
) -> None:
    def broken(event: RunEvent) -> None:
        raise RuntimeError("viewer crashed")

    outcome, _ = await run(
        device,
        make_settings(),
        call("press_key", key="BACK"),
        call("finish_task"),
        on_event=broken,
    )

    assert outcome.success
    assert device.calls == [("keys", "KEYCODE_BACK")]
