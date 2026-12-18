"""The barrier between the model and the real credentials."""

from __future__ import annotations

import logging
import os
import re

from vision_android_agent.adb import AdbEngine
from vision_android_agent.config import SECRET_PLACEHOLDERS, SENSITIVE_ENV

log = logging.getLogger(__name__)

_PLACEHOLDER_RE = re.compile(r"\$SECRET_[A-Z0-9_]+")
# Shorter values are not leak-checked: they would match ordinary text far too often.
MIN_LEAK_CHECK_LEN = 4


class SecurityViolation(Exception):
    """A model action breaks the zero-trust policy. The message is safe to show the model."""


class SecretGuard:
    """The model works with placeholders only.

    The real value is substituted here, right before it goes to ADB, and only when the
    placeholder is the whole argument and the target app has the focus.
    """

    def __init__(
        self, adb: AdbEngine, app_package: str | None, *, credentials_enabled: bool = True
    ) -> None:
        self._adb = adb
        self._app_package = app_package
        self._credentials_enabled = credentials_enabled
        self._warned_no_package = False

    async def resolve(self, text: str) -> tuple[str, str | None]:
        """Return (text for the device, the placeholder used or None)."""
        if text in SECRET_PLACEHOLDERS:
            if not self._credentials_enabled:
                raise SecurityViolation("credential input is disabled for this skill")
            value = os.getenv(SECRET_PLACEHOLDERS[text])
            if not value:
                raise SecurityViolation(f"{text} is not configured on the orchestrator side")
            await self._check_target_app()
            return value, text

        if _PLACEHOLDER_RE.search(text):
            raise SecurityViolation(
                "a credential placeholder must be the entire text argument; "
                f"allowed placeholders: {', '.join(SECRET_PLACEHOLDERS)}"
            )
        if self.contains_real_secret(text):
            # The model cannot know the real values. If it types one, a secret has leaked into
            # its context (it was visible on screen, for example): block it and raise the alarm.
            log.error("SECURITY: the model tried to type a real secret value; possible leak")
            raise SecurityViolation(
                "typing real credential values is forbidden; use the placeholders"
            )
        return text, None

    @staticmethod
    def contains_real_secret(text: str) -> bool:
        for env_name in SECRET_PLACEHOLDERS.values():
            value = os.getenv(env_name)
            if value and len(value) >= MIN_LEAK_CHECK_LEN and value in text:
                return True
        return False

    @staticmethod
    def redact(text: str) -> str:
        """Replace every real secret value in the text (the API key too), for logging."""
        for env_name in SENSITIVE_ENV:
            value = os.getenv(env_name)
            if value and len(value) >= MIN_LEAK_CHECK_LEN:
                text = text.replace(value, "<redacted>")
        return text

    async def _check_target_app(self) -> None:
        if not self._app_package:
            if not self._warned_no_package:
                log.warning("APP_PACKAGE is not set: secrets are typed without a focus check")
                self._warned_no_package = True
            return
        focused = await self._adb.foreground_package()
        if focused != self._app_package:
            log.error("SECURITY: secret input blocked, the focused package is %r", focused)
            raise SecurityViolation(
                f"credentials can only be typed into {self._app_package}, "
                f"but the focused app is {focused!r}"
            )
