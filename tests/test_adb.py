"""ADB commands and escaping.

The subprocess tests run the Python interpreter in place of adb: same code path, no device.
"""

from __future__ import annotations

import sys

import pytest

from vision_android_agent.adb import AdbEngine, AdbError, quote_for_input_text


@pytest.mark.parametrize(
    ("text", "quoted"),
    [
        ("hello", "'hello'"),
        ("two words", "'two%swords'"),
        ("S3cr3t P'w$d!", "'S3cr3t%sP'\\''w$d!'"),
        ("$HOME;rm -rf /", "'$HOME;rm%s-rf%s/'"),  # nothing is interpreted inside the quotes
    ],
)
def test_text_is_quoted_for_the_device_shell(text: str, quoted: str) -> None:
    assert quote_for_input_text(text) == quoted


@pytest.mark.parametrize(
    ("text", "message"),
    [("", "empty"), ("пароль", "ASCII"), ("tab\there", "ASCII"), ("100%s", "'%s'")],
)
def test_text_that_input_text_cannot_type_is_rejected(text: str, message: str) -> None:
    with pytest.raises(AdbError, match=message):
        quote_for_input_text(text)


class RecordingAdb(AdbEngine):
    """Records what would be sent to adb instead of starting it."""

    def __init__(self) -> None:
        super().__init__()
        self.runs: list[tuple[tuple[str, ...], bytes | None, bool]] = []

    async def _run(self, *args: str, stdin: bytes | None = None, sensitive: bool = False) -> bytes:
        self.runs.append((args, stdin, sensitive))
        return b""


async def test_gestures_build_shell_commands() -> None:
    adb = RecordingAdb()

    await adb.tap(541, 1200)
    await adb.swipe(540, 1800, 540, 600, 300)
    await adb.press_keys("KEYCODE_BACK")

    assert [args for args, _, _ in adb.runs] == [
        ("shell", "input tap 541 1200"),
        ("shell", "input swipe 540 1800 540 600 300"),
        ("shell", "input keyevent KEYCODE_BACK"),
    ]


async def test_text_goes_through_stdin_not_the_command_line() -> None:
    adb = RecordingAdb()

    await adb.input_text("S3cr3t P'w$d!", sensitive=True)

    [(args, stdin, sensitive)] = adb.runs
    assert args == ("shell",)
    assert stdin == b"input text 'S3cr3t%sP'\\''w$d!'\n"
    assert sensitive is True


@pytest.mark.parametrize("keycodes", [(), ("KEYCODE_BACK; reboot",), ("back",)])
async def test_invalid_key_codes_never_reach_the_shell(keycodes: tuple[str, ...]) -> None:
    adb = RecordingAdb()

    with pytest.raises(AdbError):
        await adb.press_keys(*keycodes)

    assert adb.runs == []


async def test_run_returns_stdout() -> None:
    adb = AdbEngine(adb_path=sys.executable)

    output = await adb._run("-c", "print('device')")

    assert output.strip() == b"device"


async def test_run_reports_a_failure_with_stderr() -> None:
    adb = AdbEngine(adb_path=sys.executable)

    with pytest.raises(AdbError, match="boom"):
        await adb._run("-c", "import sys; sys.stderr.write('boom'); sys.exit(1)")


async def test_run_redacts_stderr_of_sensitive_commands() -> None:
    adb = AdbEngine(adb_path=sys.executable)

    with pytest.raises(AdbError) as error:
        await adb._run(
            "-c", "import sys; sys.stderr.write('hunter2'); sys.exit(1)", sensitive=True
        )

    assert "<redacted>" in str(error.value)
    assert "hunter2" not in str(error.value)


async def test_run_kills_a_hanging_command() -> None:
    adb = AdbEngine(adb_path=sys.executable, timeout=1)

    with pytest.raises(AdbError, match="timed out"):
        await adb._run("-c", "import time; time.sleep(30)")


async def test_a_missing_adb_is_reported() -> None:
    adb = AdbEngine(adb_path="definitely-not-adb-0f3c")

    with pytest.raises(AdbError, match="not found"):
        await adb.ensure_device()
