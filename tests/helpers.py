"""Shared test doubles: a device that records commands, and screenshot helpers."""

from __future__ import annotations

import io
from typing import Any

from PIL import Image

from vision_android_agent.config import Settings
from vision_android_agent.screen import ScreenFrame, encode_frame

LOGIN = "alice@example.com"
PASSWORD = "S3cr3t P'w$d!"  # a space and a quote on purpose: both need escaping

BASE_SETTINGS = Settings(
    adb_path="adb",
    adb_serial=None,
    adb_timeout_sec=20.0,
    claude_model="claude-sonnet-5-5",
    claude_effort="medium",
    claude_max_tokens=16000,
    claude_fallbacks=True,
    task_goal="Log in to the app.",
    app_package="com.example.app",
    max_steps=30,
    max_security_violations=3,
    harden_show_password=True,
    action_delay_sec=0.0,  # no waiting in tests
    secret_settle_sec=0.0,
    screenshot_max_edge=1568,
    swipe_duration_ms=300,
    clear_field_max_chars=64,
    log_level="INFO",
)


def png_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def blank_png(width: int, height: int) -> bytes:
    return png_bytes(Image.new("RGB", (width, height), "white"))


class FakeDevice:
    """Stands in for AdbEngine: records every command instead of running adb."""

    def __init__(self, width: int = 1080, height: int = 2400) -> None:
        self.foreground: str | None = "com.example.app"
        self.calls: list[tuple[Any, ...]] = []
        self.show_password: str | None = "1"
        self._png = blank_png(width, height)

    async def ensure_device(self) -> None:
        pass

    async def get_show_password(self) -> str:
        return str(self.show_password)

    async def set_show_password(self, value: str | None) -> None:
        self.show_password = value

    async def capture_screen_base64(self, max_edge: int = 1568) -> ScreenFrame:
        return encode_frame(self._png, max_edge)

    async def tap(self, x: int, y: int) -> None:
        self.calls.append(("tap", x, y))

    async def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int) -> None:
        self.calls.append(("swipe", x1, y1, x2, y2, duration_ms))

    async def press_keys(self, *keycodes: str) -> None:
        self.calls.append(("keys", *keycodes))

    async def input_text(self, text: str, *, sensitive: bool = False) -> None:
        self.calls.append(("text", text, sensitive))

    async def foreground_package(self) -> str | None:
        return self.foreground
