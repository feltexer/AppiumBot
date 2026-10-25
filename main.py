"""Оркестратор: скриншот -> Claude -> перехват секретов -> действие в ADB -> повтор до finish_task."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
from typing import Any

import anthropic

from adb_engine import AdbEngine, AdbError, ScreenFrame
from config import SECRET_PLACEHOLDERS, ConfigError, Settings, missing_secrets
from vision_agent import ToolCall, VisionAgent

log = logging.getLogger("boltbot")

_PLACEHOLDER_RE = re.compile(r"\$SECRET_[A-Z0-9_]+")
_MIN_LEAK_CHECK_LEN = 4


class SecurityViolation(Exception):
    """Действие модели нарушает политику Zero-Trust; сообщение безопасно отдавать модели."""


class SecretGuard:
    """Барьер между LLM и реальными секретами.

    Модель оперирует только плейсхолдерами. Подстановка реального значения происходит здесь,
    непосредственно перед передачей в ADB, и только если плейсхолдер — весь аргумент целиком,
    а в фокусе находится целевое приложение.
    """

    def __init__(self, adb: AdbEngine, app_package: str | None) -> None:
        self._adb = adb
        self._app_package = app_package
        self._warned_no_package = False

    async def resolve(self, text: str) -> tuple[str, str | None]:
        """Возвращает (текст для устройства, использованный плейсхолдер или None)."""
        if text in SECRET_PLACEHOLDERS:
            env_name = SECRET_PLACEHOLDERS[text]
            value = os.getenv(env_name)
            if not value:
                raise SecurityViolation(f"{text} is not configured on the orchestrator side")
            await self._check_target_app()
            return value, text

        if _PLACEHOLDER_RE.search(text):
            raise SecurityViolation(
                "a credential placeholder must be the entire text argument; "
                f"allowed placeholders: {', '.join(SECRET_PLACEHOLDERS)}"
            )
        if self._contains_real_secret(text):
            # Модель не должна знать реальных значений. Если она их печатает, значит секрет
            # где-то утёк в её контекст (например, был виден на экране) — блокируем и сигналим.
            log.error("SECURITY: model tried to type a real secret value; possible leak into model context")
            raise SecurityViolation("typing real credential values is forbidden; use the placeholders")
        return text, None

    async def _check_target_app(self) -> None:
        if not self._app_package:
            if not self._warned_no_package:
                log.warning("APP_PACKAGE is not set: secrets are typed without checking the focused app")
                self._warned_no_package = True
            return
        focused = await self._adb.foreground_package()
        if focused != self._app_package:
            log.error("SECURITY: secret input blocked, focused package is %r", focused)
            raise SecurityViolation(
                f"credentials can only be typed into {self._app_package}, but the focused app is {focused!r}"
            )

    @staticmethod
    def _contains_real_secret(text: str) -> bool:
        for env_name in SECRET_PLACEHOLDERS.values():
            value = os.getenv(env_name)
            if value and len(value) >= _MIN_LEAK_CHECK_LEN and value in text:
                return True
        return False


class Orchestrator:
    def __init__(self, settings: Settings, adb: AdbEngine, agent: VisionAgent, guard: SecretGuard) -> None:
        self.settings = settings
        self.adb = adb
        self.agent = agent
        self.guard = guard

    async def _screenshot(self) -> ScreenFrame:
        return await self.adb.capture_screen_base64(self.settings.screenshot_max_edge)

    async def run(self) -> bool:
        s = self.settings
        frame = await self._screenshot()
        log.info("Device screen %dx%d, sent to Claude as %dx%d",
                 frame.device_width, frame.device_height, frame.width, frame.height)
        self.agent.start(s.task_goal, frame)
        violations = 0

        for step in range(1, s.max_steps + 1):
            turn = await self.agent.next_action()

            if turn.stop_reason == "refusal":
                log.error("Claude declined the request: %s", turn.stop_details)
                return False
            if turn.stop_reason == "max_tokens":
                log.error("Claude hit max_tokens (%d); raise BOT_MAX_TOKENS", s.claude_max_tokens)
                return False
            if turn.tool_call is None:
                log.warning("Agent stopped without an action: %s", turn.text or "<no text>")
                return False

            call = turn.tool_call
            # В input от модели реальных секретов быть не может — логировать безопасно.
            log.info("Step %d/%d: %s(%s)", step, s.max_steps, call.name, call.input)

            if call.name == "finish_task":
                log.info("Agent reported the task as complete")
                return True

            typed_secret = False
            try:
                summary, typed_secret = await self._execute(call, frame)
                is_error = False
            except SecurityViolation as exc:
                violations += 1
                summary, is_error = f"Refused by security policy: {exc}", True
                if violations >= s.max_security_violations:
                    log.error("Aborting: %d security violations", violations)
                    return False
            except (AdbError, ValueError, TypeError, KeyError) as exc:
                summary, is_error = f"Action failed: {exc}", True

            if is_error:
                log.warning("  -> %s", summary)

            # Пауза на анимацию/переход. После ввода секрета ждём дольше: Android может
            # на ~1.5 с показать последний введённый символ пароля, и он попал бы на скриншот.
            await asyncio.sleep(s.action_delay_sec + (s.secret_settle_sec if typed_secret else 0.0))
            frame = await self._screenshot()
            self.agent.add_tool_result(call.id, summary, frame, is_error=is_error)

        log.error("Step limit reached (%d) without finish_task", s.max_steps)
        return False

    async def _execute(self, call: ToolCall, frame: ScreenFrame) -> tuple[str, bool]:
        """Выполняет инструмент. Возвращает (итог для модели, был ли введён секрет)."""
        args: dict[str, Any] = call.input

        if call.name == "tap_coordinates":
            x, y = args["x"], args["y"]
            if not all(isinstance(v, int) and not isinstance(v, bool) for v in (x, y)):
                raise TypeError("x and y must be integers")
            dx, dy = frame.to_device(x, y)
            await self.adb.tap(dx, dy)
            return f"Tapped ({x}, {y}).", False

        if call.name == "type_text":
            text = args["text"]
            if not isinstance(text, str) or not text:
                raise TypeError("text must be a non-empty string")
            real_text, placeholder = await self.guard.resolve(text)
            await self.adb.input_text(real_text, sensitive=placeholder is not None)
            del real_text
            if placeholder:
                log.info("  -> injected %s from the environment", placeholder)
                # Модели возвращаем только плейсхолдер — никогда не значение.
                return f"Typed {placeholder} (the real value was injected by the orchestrator).", True
            return f"Typed {len(text)} characters.", False

        raise ValueError(f"unknown tool {call.name!r}")


async def main() -> int:
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # httpx/SDK на DEBUG логируют тела запросов (скриншоты) — держим их тише.
    for noisy in ("httpx", "httpcore", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if missing := missing_secrets():
        log.error("Missing secret environment variables: %s", ", ".join(missing))
        return 2

    adb = AdbEngine(settings.adb_path, settings.adb_serial, settings.adb_timeout_sec)
    agent = VisionAgent(settings)
    original_show_password: str | None = None

    try:
        await adb.ensure_device()
        if settings.harden_show_password:
            # Отключаем «показывать вводимые символы пароля», чтобы они не попали на скриншоты.
            original_show_password = await adb.get_show_password()
            await adb.set_show_password("0")

        orchestrator = Orchestrator(settings, adb, agent, SecretGuard(adb, settings.app_package))
        success = await orchestrator.run()
        log.info("Result: %s", "SUCCESS" if success else "FAILED")
        return 0 if success else 1

    except AdbError as exc:
        log.error("ADB error: %s", exc)
        return 3
    except anthropic.AuthenticationError:
        log.error("Anthropic authentication failed: check ANTHROPIC_API_KEY")
        return 4
    except anthropic.APIStatusError as exc:
        log.error("Anthropic API error %s (request id %s): %s", exc.status_code, exc.request_id, exc.message)
        return 4
    except anthropic.APIConnectionError as exc:
        log.error("Cannot reach the Anthropic API: %s", exc)
        return 4
    finally:
        if original_show_password is not None:
            try:
                await adb.set_show_password(original_show_password)
            except AdbError as exc:
                log.warning("Could not restore show_password setting: %s", exc)
        await agent.aclose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
