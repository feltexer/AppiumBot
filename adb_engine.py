"""Асинхронные обёртки над ADB: скриншот, тап, ввод текста. Никакой логики агента."""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import math
import re
from dataclasses import dataclass

from PIL import Image

log = logging.getLogger(__name__)

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

# Лимиты Claude Vision: 3.75 MP на картинку, ~5 MB base64 (оставляем запас).
MAX_IMAGE_PIXELS = 3_750_000
MAX_IMAGE_BYTES = 3_500_000

_FOCUS_RE = re.compile(r"\s([A-Za-z][\w.]*)/[\w.$]+")


class AdbError(RuntimeError):
    pass


@dataclass(frozen=True)
class ScreenFrame:
    """Скриншот, подготовленный для Claude, + всё, что нужно для обратного пересчёта координат."""

    base64_data: str
    media_type: str
    width: int  # размер картинки, которую видит модель
    height: int
    device_width: int  # реальный размер экрана устройства
    device_height: int

    def to_device(self, x: int, y: int) -> tuple[int, int]:
        """Переводит координаты из пространства картинки в пиксели устройства."""
        if not (0 <= x < self.width and 0 <= y < self.height):
            raise ValueError(
                f"coordinates ({x}, {y}) are outside the {self.width}x{self.height} screenshot"
            )
        dx = min(round(x * self.device_width / self.width), self.device_width - 1)
        dy = min(round(y * self.device_height / self.height), self.device_height - 1)
        return dx, dy


def _encode_frame(png: bytes, max_edge: int) -> ScreenFrame:
    with Image.open(io.BytesIO(png)) as img:
        img.load()
        device_w, device_h = img.size
        # Сами уменьшаем картинку до гарантированно допустимого размера: если её уменьшит API,
        # координаты модели перестанут совпадать с нашими, и тапы уедут.
        scale = min(1.0, max_edge / max(device_w, device_h), math.sqrt(MAX_IMAGE_PIXELS / (device_w * device_h)))
        if scale < 1.0:
            size = (max(1, int(device_w * scale)), max(1, int(device_h * scale)))
            img = img.resize(size, Image.Resampling.LANCZOS)
        width, height = img.size

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        media_type = "image/png"
        if buf.tell() > MAX_IMAGE_BYTES:
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="JPEG", quality=85)
            media_type = "image/jpeg"

    return ScreenFrame(
        base64_data=base64.standard_b64encode(buf.getvalue()).decode("ascii"),
        media_type=media_type,
        width=width,
        height=height,
        device_width=device_w,
        device_height=device_h,
    )


def _quote_for_input_text(text: str) -> str:
    """Готовит строку для `input text` внутри device-shell.

    `input text` понимает `%s` как пробел, а сама строка проходит через sh на устройстве,
    поэтому заворачиваем её в одинарные кавычки (внутри них sh ничего не интерпретирует).
    Сообщения об ошибках намеренно не содержат сам текст — он может быть секретом.
    """
    if not text:
        raise AdbError("text is empty")
    if any(not 32 <= ord(ch) < 127 for ch in text):
        raise AdbError("`adb shell input text` supports printable ASCII only")
    if "%s" in text:
        raise AdbError("text contains the literal sequence '%s', which `input text` turns into a space")
    escaped = text.replace(" ", "%s").replace("'", "'\\''")
    return f"'{escaped}'"


class AdbEngine:
    def __init__(self, adb_path: str = "adb", serial: str | None = None, timeout: float = 20.0) -> None:
        self._base = [adb_path, *(["-s", serial] if serial else [])]
        self._timeout = timeout

    async def _run(self, *args: str, stdin: bytes | None = None, sensitive: bool = False) -> bytes:
        try:
            proc = await asyncio.create_subprocess_exec(
                *self._base,
                *args,
                stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise AdbError(f"adb executable not found: {self._base[0]!r}") from exc

        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(stdin), self._timeout)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise AdbError(f"adb {args[0]} timed out after {self._timeout:.0f}s") from None

        if proc.returncode != 0:
            detail = "<redacted>" if sensitive else stderr.decode(errors="replace").strip()
            raise AdbError(f"adb {args[0]} failed (exit {proc.returncode}): {detail}")
        return stdout

    async def _shell(self, command: str) -> str:
        out = await self._run("shell", command)
        return out.decode(errors="replace").strip()

    async def ensure_device(self) -> None:
        state = (await self._run("get-state")).decode().strip()
        if state != "device":
            raise AdbError(f"device is not ready (state: {state!r})")

    async def screencap_png(self) -> bytes:
        # exec-out, а не shell: старый протокол `adb shell` заменяет \n на \r\n и ломает PNG
        # (особенно на Windows). Команда та же — `screencap -p`, но с бинарно-чистым каналом.
        png = await self._run("exec-out", "screencap", "-p")
        if not png.startswith(PNG_SIGNATURE):
            raise AdbError("screencap returned data that is not a PNG")
        return png

    async def capture_screen_base64(self, max_edge: int = 1568) -> ScreenFrame:
        png = await self.screencap_png()
        return await asyncio.to_thread(_encode_frame, png, max_edge)

    async def tap(self, x: int, y: int) -> None:
        await self._shell(f"input tap {int(x)} {int(y)}")

    async def input_text(self, text: str, *, sensitive: bool = False) -> None:
        """Вводит текст в сфокусированное поле.

        Команда передаётся в device-shell через stdin, а не аргументом: так значение
        (возможно, пароль) не попадает в командную строку процесса adb на хосте,
        которую видят другие процессы пользователя.
        """
        command = f"input text {_quote_for_input_text(text)}\n"
        await self._run("shell", stdin=command.encode("ascii"), sensitive=sensitive)

    async def foreground_package(self) -> str | None:
        """Пакет окна, которое сейчас получает ввод (None, если определить не удалось)."""
        dump = await self._shell("dumpsys window")
        for key in ("mCurrentFocus=", "mFocusedApp="):
            for line in dump.splitlines():
                if key in line and (match := _FOCUS_RE.search(line)):
                    return match.group(1)
        return None

    async def get_show_password(self) -> str:
        return await self._shell("settings get system show_password")

    async def set_show_password(self, value: str | None) -> None:
        """value=None удаляет ключ (возврат к системному значению по умолчанию)."""
        if value is None or value == "null":
            await self._shell("settings delete system show_password")
        else:
            await self._shell(f"settings put system show_password {int(value)}")
