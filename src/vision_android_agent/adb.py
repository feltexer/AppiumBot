"""Async wrappers around ADB: screenshot, tap, swipe, key events and text input. No agent logic."""

from __future__ import annotations

import asyncio
import logging
import os
import re

from vision_android_agent.config import SENSITIVE_ENV
from vision_android_agent.screen import ScreenFrame, encode_frame

log = logging.getLogger(__name__)

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

_FOCUS_RE = re.compile(r"\s([A-Za-z][\w.]*)/[\w.$]+")
_KEYCODE_RE = re.compile(r"KEYCODE_[A-Z0-9_]+")
_PACKAGE_RE = re.compile(r"package:([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*)")


class AdbError(RuntimeError):
    pass


def child_environment() -> dict[str, str]:
    """The environment for adb, without the secrets.

    The adb client may start the adb server, a daemon that outlives the run and would keep a
    copy of every variable it inherits.
    """
    return {name: value for name, value in os.environ.items() if name not in SENSITIVE_ENV}


def quote_for_input_text(text: str) -> str:
    """Prepare a string for `input text` inside the device shell.

    `input text` reads `%s` as a space, and the string passes through sh on the device, so it
    is wrapped in single quotes (sh interprets nothing inside them). Error messages deliberately
    do not quote the text: it may be a secret.
    """
    if not text:
        raise AdbError("text is empty")
    if any(not 32 <= ord(ch) < 127 for ch in text):
        raise AdbError("`adb shell input text` supports printable ASCII only")
    if "%s" in text:
        raise AdbError(
            "text contains the literal sequence '%s', which `input text` turns into a space"
        )
    escaped = text.replace(" ", "%s").replace("'", "'\\''")
    return f"'{escaped}'"


class AdbEngine:
    def __init__(
        self, adb_path: str = "adb", serial: str | None = None, timeout: float = 20.0
    ) -> None:
        self._adb_path = adb_path
        self._base = [adb_path, *(["-s", serial] if serial else [])]
        self._timeout = timeout

    async def _run(
        self,
        *args: str,
        stdin: bytes | None = None,
        sensitive: bool = False,
        scoped: bool = True,
    ) -> bytes:
        """Run one adb command. scoped=False leaves out `-s SERIAL` (host commands)."""
        # An argument list, never a host shell: nothing can be injected, and no secret ends up
        # in a command line that other processes can read.
        base = self._base if scoped else [self._adb_path]
        try:
            proc = await asyncio.create_subprocess_exec(
                *base,
                *args,
                stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=child_environment(),
            )
        except FileNotFoundError as exc:
            raise AdbError(f"adb executable not found: {self._base[0]!r}") from exc

        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(stdin), self._timeout)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise AdbError(f"adb {args[0]} timed out after {self._timeout:g}s") from None

        if proc.returncode != 0:
            detail = "<redacted>" if sensitive else stderr.decode(errors="replace").strip()
            raise AdbError(f"adb {args[0]} failed (exit {proc.returncode}): {detail}")
        return stdout

    async def _shell(self, command: str) -> str:
        out = await self._run("shell", command)
        return out.decode(errors="replace").strip()

    async def devices(self) -> list[tuple[str, str]]:
        """(serial, state) of every device `adb devices` lists, whatever the serial setting."""
        out = (await self._run("devices", scoped=False)).decode(errors="replace")
        found = []
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 2 and not line.startswith(("List of", "*")):
                found.append((parts[0], parts[1]))
        return found

    async def installed_packages(self) -> list[str]:
        output = await self._shell("pm list packages")
        return sorted({
            match.group(1)
            for line in output.splitlines()
            if (match := _PACKAGE_RE.fullmatch(line.strip()))
        })

    async def ensure_device(self) -> None:
        state = (await self._run("get-state")).decode().strip()
        if state != "device":
            raise AdbError(f"device is not ready (state: {state!r})")

    async def screencap_png(self) -> bytes:
        # exec-out, not shell: the old `adb shell` protocol turns \n into \r\n and corrupts the
        # PNG (especially on Windows). Same `screencap -p`, but over a binary-safe channel.
        png = await self._run("exec-out", "screencap", "-p")
        if not png.startswith(PNG_SIGNATURE):
            raise AdbError("screencap returned data that is not a PNG")
        return png

    async def capture_screen_base64(self, max_edge: int = 1568) -> ScreenFrame:
        png = await self.screencap_png()
        # Pillow work is CPU-bound: run it in a thread so the event loop stays responsive.
        return await asyncio.to_thread(encode_frame, png, max_edge)

    async def tap(self, x: int, y: int) -> None:
        await self._shell(f"input tap {int(x)} {int(y)}")

    async def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int) -> None:
        await self._shell(f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(duration_ms)}")

    async def press_keys(self, *keycodes: str) -> None:
        """Send one or more key events, e.g. press_keys("KEYCODE_BACK")."""
        if not keycodes:
            raise AdbError("no key codes given")
        if not all(_KEYCODE_RE.fullmatch(code) for code in keycodes):
            raise AdbError("invalid key code")  # they go into a device shell command
        await self._shell("input keyevent " + " ".join(keycodes))

    async def input_text(self, text: str, *, sensitive: bool = False) -> None:
        """Type text into the focused field.

        The command reaches the device shell through stdin, not as an argument, so the value
        (possibly a password) never appears in the command line of the adb process on the host,
        which other processes of the same user can read.
        """
        command = f"input text {quote_for_input_text(text)}\n"
        await self._run("shell", stdin=command.encode("ascii"), sensitive=sensitive)

    async def foreground_package(self) -> str | None:
        """The package of the window that receives input (None if it cannot be determined)."""
        dump = await self._shell("dumpsys window")
        for key in ("mCurrentFocus=", "mFocusedApp="):
            for line in dump.splitlines():
                if key in line and (match := _FOCUS_RE.search(line)):
                    return match.group(1)
        return None

    async def get_show_password(self) -> str:
        return await self._shell("settings get system show_password")

    async def set_show_password(self, value: str | None) -> None:
        """value=None deletes the key (back to the system default)."""
        if value is None or value == "null":
            await self._shell("settings delete system show_password")
        else:
            await self._shell(f"settings put system show_password {int(value)}")
