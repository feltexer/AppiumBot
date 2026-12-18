"""The loop: screenshot -> Claude -> secret guard -> ADB action -> repeat until the task ends."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vision_android_agent.adb import AdbEngine, AdbError
from vision_android_agent.agent import PRESSABLE_KEYS, ToolCall, VisionAgent
from vision_android_agent.config import Settings
from vision_android_agent.guard import SecretGuard, SecurityViolation
from vision_android_agent.screen import ScreenFrame

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunOutcome:
    success: bool
    steps: int
    reason: str


# Events for a live view of the run (the control panel). Text in them is already redacted.


@dataclass(frozen=True)
class ScreenEvent:
    """A new screenshot: the image the model is about to see."""

    frame: ScreenFrame


@dataclass(frozen=True)
class ActionEvent:
    """The model chose an action on the latest screenshot."""

    step: int
    max_steps: int
    action: str
    points: tuple[tuple[int, int], ...]  # screenshot pixels it touches (tap, swipe ends)
    note: str  # the model's text next to the call


@dataclass(frozen=True)
class ResultEvent:
    """What the action did, as the model is told."""

    step: int
    summary: str
    is_error: bool


RunEvent = ScreenEvent | ActionEvent | ResultEvent
EventSink = Callable[[RunEvent], None]


class Orchestrator:
    def __init__(
        self,
        settings: Settings,
        adb: AdbEngine,
        agent: VisionAgent,
        guard: SecretGuard,
        on_event: EventSink | None = None,
    ) -> None:
        self.settings = settings
        self.adb = adb
        self.agent = agent
        self.guard = guard
        self._on_event = on_event

    def _emit(self, event: RunEvent) -> None:
        if self._on_event is None:
            return
        try:
            self._on_event(event)
        except Exception:
            # A broken viewer must not break the run.
            log.warning("Event listener failed on %s", type(event).__name__, exc_info=True)

    async def _screenshot(self) -> ScreenFrame:
        frame = await self.adb.capture_screen_base64(self.settings.screenshot_max_edge)
        self._emit(ScreenEvent(frame))
        return frame

    async def run(self) -> RunOutcome:
        s = self.settings
        frame = await self._screenshot()
        log.info(
            "Device screen %dx%d, sent to Claude as %dx%d",
            frame.device_width,
            frame.device_height,
            frame.width,
            frame.height,
        )
        self.agent.start(s.task_goal, frame)
        violations = 0

        for step in range(1, s.max_steps + 1):
            turn = await self.agent.next_action()

            if turn.stop_reason == "refusal":
                return RunOutcome(False, step, f"Claude declined the request: {turn.stop_details}")
            if turn.stop_reason == "max_tokens":
                return RunOutcome(False, step, "Claude hit max_tokens; raise BOT_MAX_TOKENS")
            if turn.tool_call is None:
                text = self.guard.redact(turn.text) or "-"
                return RunOutcome(False, step, f"stopped without an action: {text}")

            call = turn.tool_call
            # The model may have leaked a real secret into its input: never log it as it is.
            action = self.guard.redact(_describe(call))
            log.info("Step %d/%d: %s", step, s.max_steps, action)
            self._emit(
                ActionEvent(step, s.max_steps, action, _points(call), self.guard.redact(turn.text))
            )

            if call.name == "finish_task":
                return RunOutcome(True, step, "the agent reported the task as complete")
            if call.name == "report_blocked":
                reason = self.guard.redact(str(call.input.get("reason", "")).strip())
                return RunOutcome(False, step, f"blocked: {reason or 'no reason given'}")

            typed_secret = False
            try:
                summary, typed_secret = await self._execute(call, frame)
                is_error = False
            except SecurityViolation as exc:
                violations += 1
                summary, is_error = f"Refused by security policy: {exc}", True
                if violations >= s.max_security_violations:
                    reason = f"aborted after {violations} security violations"
                    return RunOutcome(False, step, reason)
            except (AdbError, ValueError, TypeError, KeyError) as exc:
                # A failed action does not end the run: the model sees the error and can adapt.
                summary, is_error = f"Action failed: {exc}", True

            if is_error:
                log.warning("  -> %s", summary)
            self._emit(ResultEvent(step, self.guard.redact(summary), is_error))

            # Wait for animations and transitions. After a secret, wait longer: Android may show
            # the last typed password character for about 1.5 s, and it would be on the screenshot.
            await asyncio.sleep(s.action_delay_sec + (s.secret_settle_sec if typed_secret else 0.0))
            frame = await self._screenshot()
            self.agent.add_tool_result(call.id, summary, frame, is_error=is_error)

        return RunOutcome(False, s.max_steps, f"step limit ({s.max_steps}) reached")

    async def _execute(self, call: ToolCall, frame: ScreenFrame) -> tuple[str, bool]:
        """Run one tool. Returns (the summary for the model, whether a secret was typed)."""
        args = call.input
        match call.name:
            case "tap_coordinates":
                x, y = _ints(args, "x", "y")
                await self.adb.tap(*frame.to_device(x, y))
                return f"Tapped ({x}, {y}).", False

            case "swipe":
                x1, y1, x2, y2 = _ints(args, "x1", "y1", "x2", "y2")
                start, end = frame.to_device(x1, y1), frame.to_device(x2, y2)
                await self.adb.swipe(*start, *end, self.settings.swipe_duration_ms)
                return f"Swiped from ({x1}, {y1}) to ({x2}, {y2}).", False

            case "type_text":
                text = args["text"]
                if not isinstance(text, str) or not text:
                    raise TypeError("text must be a non-empty string")
                real_text, placeholder = await self.guard.resolve(text)
                await self.adb.input_text(real_text, sensitive=placeholder is not None)
                del real_text
                if placeholder:
                    log.info("  -> injected %s from the environment", placeholder)
                    # The model gets the placeholder back, never the value.
                    return f"Typed {placeholder} (the real value was injected).", True
                return f"Typed {len(text)} characters.", False

            case "clear_field":
                count = self.settings.clear_field_max_chars
                # Move the cursor to the end of the field, then delete backwards.
                await self.adb.press_keys("KEYCODE_MOVE_END", *["KEYCODE_DEL"] * count)
                return f"Cleared the focused field (up to {count} characters).", False

            case "press_key":
                key = args["key"]
                if key not in PRESSABLE_KEYS:
                    raise ValueError(f"unsupported key {key!r}; use one of {list(PRESSABLE_KEYS)}")
                await self.adb.press_keys(PRESSABLE_KEYS[key])
                return f"Pressed {key}.", False

            case _:
                raise ValueError(f"unknown tool {call.name!r}")


def _ints(args: dict[str, Any], *names: str) -> list[int]:
    values = [args[name] for name in names]
    # bool is a subclass of int in Python, so it is excluded explicitly.
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in values):
        raise TypeError(f"{', '.join(names)} must be integers")
    return values


def _points(call: ToolCall) -> tuple[tuple[int, int], ...]:
    """The screenshot points a tap or a swipe touches; nothing for malformed arguments."""
    pairs = {"tap_coordinates": [("x", "y")], "swipe": [("x1", "y1"), ("x2", "y2")]}
    try:
        return tuple(
            (x, y) for x, y in (_ints(call.input, *names) for names in pairs.get(call.name, []))
        )
    except (KeyError, TypeError):
        return ()


def _describe(call: ToolCall) -> str:
    arguments = ", ".join(f"{key}={value!r}" for key, value in call.input.items())
    return f"{call.name}({arguments})"
