"""The Claude client with a fake SDK client: request shape, tool schemas and history handling."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from tests.helpers import blank_png
from vision_android_agent.agent import FALLBACK_BETA, SYSTEM_PROMPT, TOOLS, VisionAgent
from vision_android_agent.config import Settings
from vision_android_agent.screen import ScreenFrame, encode_frame

SettingsFactory = Callable[..., Settings]


class FakeMessages:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = responses
        self.requests: list[dict[str, Any]] = []

    async def create(self, **params: Any) -> Any:
        # A copy of the history as it was sent: the agent keeps appending to the same list.
        self.requests.append(params | {"messages": list(params["messages"])})
        return self.responses.pop(0)


class FakeClient:
    """Mimics AsyncAnthropic's messages.create and beta.messages.create."""

    def __init__(self, *responses: Any) -> None:
        self.messages = FakeMessages(list(responses))
        self.beta = SimpleNamespace(messages=self.messages)
        self.closed = False

    async def close(self) -> None:
        self.closed = True


def response(*blocks: Any, stop_reason: str = "tool_use") -> Any:
    usage = SimpleNamespace(input_tokens=1200, cache_read_input_tokens=900, output_tokens=40)
    return SimpleNamespace(
        content=list(blocks),
        stop_reason=stop_reason,
        stop_details=None,
        model="claude-sonnet-5-5",
        usage=usage,
    )


def tool_use(block_id: str, name: str, **arguments: Any) -> Any:
    return SimpleNamespace(type="tool_use", id=block_id, name=name, input=arguments)


def text(value: str) -> Any:
    return SimpleNamespace(type="text", text=value)


@pytest.fixture
def frame() -> ScreenFrame:
    return encode_frame(blank_png(1080, 2400), max_edge=1568)


def test_every_tool_is_strict_with_all_arguments_required() -> None:
    names = [tool["name"] for tool in TOOLS]

    assert names == [
        "tap_coordinates",
        "swipe",
        "type_text",
        "clear_field",
        "press_key",
        "finish_task",
        "report_blocked",
    ]
    for tool in TOOLS:
        schema = tool["input_schema"]
        assert tool["strict"] is True
        assert schema["additionalProperties"] is False
        assert schema["required"] == list(schema["properties"])


async def test_the_request_uses_fallbacks_effort_caching_and_one_action_per_turn(
    make_settings: SettingsFactory, frame: ScreenFrame
) -> None:
    client = FakeClient(response(tool_use("toolu_1", "finish_task")))
    agent = VisionAgent(make_settings(claude_effort="high"), client=client)
    agent.start("Log in.", frame)

    await agent.next_action()

    [request] = client.messages.requests
    assert request["betas"] == [FALLBACK_BETA]
    assert request["fallbacks"] == "default"
    assert request["model"] == "claude-sonnet-5-5"
    assert request["system"] == SYSTEM_PROMPT
    assert request["tools"] == TOOLS
    assert request["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
    assert request["output_config"] == {"effort": "high"}
    assert request["cache_control"] == {"type": "ephemeral"}


async def test_without_fallbacks_no_beta_is_sent(
    make_settings: SettingsFactory, frame: ScreenFrame
) -> None:
    client = FakeClient(response(tool_use("toolu_1", "finish_task")))
    agent = VisionAgent(make_settings(claude_fallbacks=False), client=client)
    agent.start("Log in.", frame)

    await agent.next_action()

    [request] = client.messages.requests
    assert "betas" not in request
    assert "fallbacks" not in request


async def test_the_first_message_holds_the_screenshot_and_the_task(
    make_settings: SettingsFactory, frame: ScreenFrame
) -> None:
    agent = VisionAgent(make_settings(), client=FakeClient())

    agent.start("Log in.", frame)

    [first] = agent.messages
    image, caption = first["content"]
    assert image["type"] == "image"
    assert image["source"]["media_type"] == "image/png"
    assert caption["text"] == "Task: Log in.\n\nCurrent screenshot: 705x1568 px."


async def test_a_turn_returns_the_tool_call_and_the_text(
    make_settings: SettingsFactory, frame: ScreenFrame
) -> None:
    client = FakeClient(
        response(text("Tapping Sign in."), tool_use("toolu_1", "tap_coordinates", x=1, y=2))
    )
    agent = VisionAgent(make_settings(), client=client)
    agent.start("Log in.", frame)

    turn = await agent.next_action()

    assert turn.stop_reason == "tool_use"
    assert turn.text == "Tapping Sign in."
    assert turn.tool_call is not None
    assert (turn.tool_call.id, turn.tool_call.name, turn.tool_call.input) == (
        "toolu_1",
        "tap_coordinates",
        {"x": 1, "y": 2},
    )


async def test_a_result_carries_the_new_screenshot_inside_the_tool_result(
    make_settings: SettingsFactory, frame: ScreenFrame
) -> None:
    client = FakeClient(response(tool_use("toolu_1", "tap_coordinates", x=1, y=2)))
    agent = VisionAgent(make_settings(), client=client)
    agent.start("Log in.", frame)
    await agent.next_action()

    agent.add_tool_result("toolu_1", "Tapped (1, 2).", frame)

    [result] = agent.messages[-1]["content"]
    assert result["type"] == "tool_result"
    assert result["tool_use_id"] == "toolu_1"
    summary, image = result["content"]
    assert summary["text"].startswith("Tapped (1, 2).")
    assert image["type"] == "image"


async def test_an_error_result_keeps_the_screenshot_beside_it(
    make_settings: SettingsFactory, frame: ScreenFrame
) -> None:
    client = FakeClient(response(tool_use("toolu_1", "type_text", text="x")))
    agent = VisionAgent(make_settings(), client=client)
    agent.start("Log in.", frame)
    await agent.next_action()

    agent.add_tool_result("toolu_1", "Refused by security policy: ...", frame, is_error=True)

    result, caption, image = agent.messages[-1]["content"]
    assert result == {
        "type": "tool_result",
        "tool_use_id": "toolu_1",
        "content": "Refused by security policy: ...",
        "is_error": True,
    }
    assert caption["type"] == "text"
    assert image["type"] == "image"


async def test_extra_tool_calls_are_answered_but_not_executed(
    make_settings: SettingsFactory, frame: ScreenFrame
) -> None:
    client = FakeClient(
        response(
            tool_use("toolu_1", "tap_coordinates", x=1, y=2),
            tool_use("toolu_2", "tap_coordinates", x=3, y=4),
        )
    )
    agent = VisionAgent(make_settings(), client=client)
    agent.start("Log in.", frame)
    await agent.next_action()

    agent.add_tool_result("toolu_1", "Tapped (1, 2).", frame)

    answered = {block["tool_use_id"]: block for block in agent.messages[-1]["content"]}
    assert set(answered) == {"toolu_1", "toolu_2"}
    assert answered["toolu_2"]["is_error"] is True


async def test_the_history_is_append_only(
    make_settings: SettingsFactory, frame: ScreenFrame
) -> None:
    client = FakeClient(
        response(tool_use("toolu_1", "tap_coordinates", x=1, y=2)),
        response(tool_use("toolu_2", "finish_task")),
    )
    agent = VisionAgent(make_settings(), client=client)
    agent.start("Log in.", frame)
    await agent.next_action()
    agent.add_tool_result("toolu_1", "Tapped (1, 2).", frame)
    await agent.next_action()

    first, second = (request["messages"] for request in client.messages.requests)
    assert second[: len(first)] == first  # the earlier request is an exact prefix of the later
    assert [message["role"] for message in agent.messages] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]


async def test_closing_closes_the_client(make_settings: SettingsFactory) -> None:
    client = FakeClient()
    agent = VisionAgent(make_settings(), client=client)

    await agent.aclose()

    assert client.closed
