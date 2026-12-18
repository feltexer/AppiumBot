"""A local control panel: credentials, settings, start and stop, and a live view of the run.

Security model (details in docs/architecture.md § 9):
- served on 127.0.0.1 only; the Host header must be 127.0.0.1 or localhost (DNS rebinding);
- the API needs the one-time link printed at start, which sets an HttpOnly, SameSite=Strict
  cookie; state-changing requests must also be same-origin JSON;
- secrets are write-only: they go into this process's environment, where `SecretGuard` reads
  them at the moment of typing, and no response ever carries them back; "remember" stores them
  in the system keyring, never in a file;
- everything sent to the page passes through `SecretGuard.redact()`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import secrets
import socket
import sys
import time
import webbrowser
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from functools import partial
from importlib import resources
from pathlib import Path
from typing import Any, Protocol

from dotenv import dotenv_values, load_dotenv, set_key, unset_key

from vision_android_agent import __version__
from vision_android_agent.adb import AdbEngine, AdbError, quote_for_input_text
from vision_android_agent.config import (
    EFFORT_LEVELS,
    LOG_LEVELS,
    SECRET_PLACEHOLDERS,
    TASK_SKILLS,
    ConfigError,
    Settings,
    missing_secrets,
)
from vision_android_agent.demo import replay_demo
from vision_android_agent.guard import SecretGuard
from vision_android_agent.orchestrator import (
    ActionEvent,
    EventSink,
    ResultEvent,
    RunEvent,
    ScreenEvent,
)
from vision_android_agent.runner import (
    EXIT_CONFIG,
    EXIT_NOT_COMPLETED,
    RunReport,
    configure_logging,
    run_agent,
)

try:
    import uvicorn
    from starlette.applications import Starlette
    from starlette.datastructures import MutableHeaders
    from starlette.middleware import Middleware
    from starlette.middleware.trustedhost import TrustedHostMiddleware
    from starlette.requests import Request
    from starlette.responses import (
        HTMLResponse,
        JSONResponse,
        RedirectResponse,
        Response,
        StreamingResponse,
    )
    from starlette.routing import Route
    from starlette.types import ASGIApp, Message, Receive, Scope, Send
except ImportError as exc:  # pragma: no cover - depends on the installed extras
    raise SystemExit(
        'The control panel needs its extra dependencies: pip install -e ".[panel]"'
    ) from exc

log = logging.getLogger(__name__)

HOST = "127.0.0.1"
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
DEFAULT_PORT = 8765
KEYRING_SERVICE = "vision-android-agent"

MAX_SECRET_LEN = 4096
MAX_SETTING_LEN = 4000
LOG_LINES_KEPT = 500
QUEUE_SIZE = 64
KEEPALIVE_SEC = 15.0

# Everything the panel may set as a secret. A new placeholder secret appears here by itself.
PANEL_SECRETS: dict[str, str] = {
    "ANTHROPIC_API_KEY": "Not needed after `ant auth login`.",
    **{env: f"Typed where the model asks for {ph}." for ph, env in SECRET_PLACEHOLDERS.items()},
}
MODEL_OPTIONS = (
    "claude-sonnet-5-5",
    "claude-haiku-5-5",
    "claude-opus-5-5",
    "claude-fable-5-2",
)
SECRET_LABELS = {
    "ANTHROPIC_API_KEY": "Anthropic API key",
    "APP_LOGIN": "App login",
    "APP_PASSWORD": "App password",
}

SECURITY_HEADERS = {
    "content-security-policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    ),
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "cache-control": "no-store",
}


@dataclass(frozen=True)
class Field:
    """A setting on the form. `attr` names the `Settings` attribute that holds its default."""

    name: str
    attr: str
    label: str
    group: str
    kind: str = "text"  # text | textarea | number | bool | select | choice | device
    options: tuple[str, ...] = ()
    help: str = ""


FIELDS: tuple[Field, ...] = (
    Field("TASK_SKILL", "task_skill", "Skill", "Task", "select", TASK_SKILLS),
    Field("TASK_GOAL", "task_goal", "Goal", "Task", "textarea"),
    Field("ADB_SERIAL", "adb_serial", "Device", "Device", "device"),
    Field(
        "APP_PACKAGE",
        "app_package",
        "Target app",
        "Device",
        "choice",
        help="Choose which app may receive saved credentials.",
    ),
    Field("BOT_MODEL", "claude_model", "Model", "Model", "choice", MODEL_OPTIONS),
    Field("BOT_EFFORT", "claude_effort", "Effort", "Model options", "select", EFFORT_LEVELS),
    Field(
        "BOT_MAX_TOKENS", "claude_max_tokens", "Max tokens per answer", "Model options", "number"
    ),
    Field(
        "BOT_FALLBACKS",
        "claude_fallbacks",
        "Server-side fallbacks",
        "Model options",
        "bool",
        help="Retry on a fallback model when a safety classifier declines.",
    ),
    Field("ADB_PATH", "adb_path", "ADB executable", "Advanced", "choice"),
    Field("ADB_TIMEOUT_SEC", "adb_timeout_sec", "ADB command timeout, s", "Advanced", "number"),
    Field("MAX_STEPS", "max_steps", "Step limit", "Advanced", "number"),
    Field(
        "MAX_SECURITY_VIOLATIONS",
        "max_security_violations",
        "Security violations before abort",
        "Advanced",
        "number",
    ),
    Field(
        "HARDEN_SHOW_PASSWORD",
        "harden_show_password",
        "Hide typed password characters",
        "Advanced",
        "bool",
    ),
    Field("ACTION_DELAY_SEC", "action_delay_sec", "Pause after an action, s", "Advanced", "number"),
    Field(
        "SECRET_SETTLE_SEC",
        "secret_settle_sec",
        "Extra pause after a secret, s",
        "Advanced",
        "number",
    ),
    Field(
        "SCREENSHOT_MAX_EDGE",
        "screenshot_max_edge",
        "Screenshot long side, px",
        "Advanced",
        "number",
    ),
    Field("SWIPE_DURATION_MS", "swipe_duration_ms", "Swipe duration, ms", "Advanced", "number"),
    Field(
        "CLEAR_FIELD_MAX_CHARS",
        "clear_field_max_chars",
        "clear_field deletes up to",
        "Advanced",
        "number",
    ),
    Field("LOG_LEVEL", "log_level", "Log level", "Advanced", "select", LOG_LEVELS),
)
FIELD_BY_NAME = {f.name: f for f in FIELDS}


class PanelError(Exception):
    """A request the panel refuses. The message is shown on the page: never put a secret in it."""

    status_code = 400


class Conflict(PanelError):
    status_code = 409


# --- The keyring ------------------------------------------------------------------------------


class SecretStore(Protocol):
    @property
    def available(self) -> bool: ...

    @property
    def description(self) -> str: ...

    def load(self, name: str) -> str | None: ...

    def save(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> None: ...


class KeyringStore:
    """The system keyring (Windows Credential Manager, macOS Keychain, Secret Service)."""

    def __init__(self, service: str = KEYRING_SERVICE) -> None:
        self._service = service
        try:
            import keyring
            from keyring.backends import fail
        except ImportError:
            self._backend = None
            return
        backend = keyring.get_keyring()
        self._backend = None if isinstance(backend, fail.Keyring) else backend

    @property
    def available(self) -> bool:
        return self._backend is not None

    @property
    def description(self) -> str:
        if self._backend is None:
            return "no system keyring"
        kind = type(self._backend).__name__
        friendly = {
            "WinVaultKeyring": "Windows Credential Manager",
            "Keyring": "macOS Keychain" if sys.platform == "darwin" else "",
        }
        return friendly.get(kind) or self._backend.name

    def load(self, name: str) -> str | None:
        if self._backend is None:
            return None
        value = self._call("read", self._backend.get_password, self._service, name)
        return value if isinstance(value, str) else None

    def save(self, name: str, value: str) -> None:
        if self._backend is None:
            raise PanelError("no system keyring is available")
        self._call("save", self._backend.set_password, self._service, name, value)

    def delete(self, name: str) -> None:
        if self._backend is None:
            return
        import keyring.errors

        try:
            self._backend.delete_password(self._service, name)
        except keyring.errors.PasswordDeleteError:
            pass  # nothing stored
        except Exception as exc:
            raise PanelError(
                f"could not remove {name} from the keyring ({type(exc).__name__})"
            ) from None

    @staticmethod
    def _call(verb: str, func: Callable[..., Any], *args: str) -> Any:
        try:
            return func(*args)
        except Exception as exc:
            # The exception text is not shown: a backend could echo what it was given.
            raise PanelError(
                f"could not {verb} {args[1]} in the keyring ({type(exc).__name__})"
            ) from None


# --- Events for the page ----------------------------------------------------------------------


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload)}\n\n"


class EventHub:
    """Fans events out to every open page.

    The run never waits for a page: a slow page loses its oldest events. A page that connects
    gets the current picture first (status, recent log, latest screenshot and action).
    """

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subscribers: set[asyncio.Queue[str | None]] = set()
        self._log: deque[str] = deque(maxlen=LOG_LINES_KEPT)
        self._latest: dict[str, str] = {}  # kind -> message: status, screen, action, result
        self._closed = False

    def attach(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def publish(self, payload: dict[str, Any]) -> None:
        """Call from the event loop's thread."""
        message = _sse(payload)
        kind = payload["kind"]
        if kind == "log":
            self._log.append(message)
        else:
            if kind == "screen":  # the action and its result belong to the previous screenshot
                self._latest.pop("action", None)
                self._latest.pop("result", None)
            self._latest[kind] = message
        for queue in self._subscribers:
            _put_dropping_oldest(queue, message)

    def publish_threadsafe(self, payload: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self.publish(payload)
        else:
            with contextlib.suppress(RuntimeError):  # the loop closed in between
                loop.call_soon_threadsafe(self.publish, payload)

    def publish_run_event(self, event: RunEvent) -> None:
        """The orchestrator's event sink. Its text is redacted already; redact again anyway."""
        redact = SecretGuard.redact
        match event:
            case ScreenEvent(frame=frame):
                self.publish(
                    {
                        "kind": "screen",
                        "image": f"data:{frame.media_type};base64,{frame.base64_data}",
                        "width": frame.width,
                        "height": frame.height,
                        "device": [frame.device_width, frame.device_height],
                    }
                )
            case ActionEvent():
                self.publish(
                    {
                        "kind": "action",
                        "step": event.step,
                        "max_steps": event.max_steps,
                        "action": redact(event.action),
                        "points": [list(p) for p in event.points],
                        "note": redact(event.note),
                    }
                )
            case ResultEvent():
                self.publish(
                    {
                        "kind": "result",
                        "step": event.step,
                        "summary": redact(event.summary),
                        "is_error": event.is_error,
                    }
                )

    def clear_run(self) -> None:
        for kind in ("screen", "action", "result"):
            self._latest.pop(kind, None)

    async def subscribe(self) -> AsyncIterator[str]:
        queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=QUEUE_SIZE)
        # Snapshot and registration happen without an await in between: nothing is missed.
        snapshot = [
            *([self._latest["status"]] if "status" in self._latest else []),
            *self._log,
            *(self._latest[k] for k in ("screen", "action", "result") if k in self._latest),
        ]
        self._subscribers.add(queue)
        try:
            for message in snapshot:
                yield message
            while not self._closed:
                try:
                    item = await asyncio.wait_for(queue.get(), KEEPALIVE_SEC)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                if item is None:
                    return
                yield item
        finally:
            self._subscribers.discard(queue)

    def close(self) -> None:
        """End every stream, so the server can shut down without waiting for the pages."""
        self._closed = True
        for queue in self._subscribers:
            _put_dropping_oldest(queue, None)

    def close_threadsafe(self) -> None:
        loop = self._loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self.close)


def _put_dropping_oldest(queue: asyncio.Queue[str | None], item: str | None) -> None:
    if queue.full():
        queue.get_nowait()
    queue.put_nowait(item)


class HubLogHandler(logging.Handler):
    """Sends log records to the page, redacted."""

    def __init__(self, hub: EventHub) -> None:
        super().__init__()
        self._hub = hub
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._hub.publish_threadsafe(
                {
                    "kind": "log",
                    "time": time.strftime("%H:%M:%S", time.localtime(record.created)),
                    "level": record.levelname,
                    "logger": record.name,
                    "message": SecretGuard.redact(self.format(record)),
                }
            )
        except Exception:
            self.handleError(record)


# --- Panel state ------------------------------------------------------------------------------

Runner = Callable[[Settings, EventSink], Awaitable[RunReport]]
DeviceLister = Callable[[Settings], Awaitable[list[tuple[str, str]]]]
PackageLister = Callable[[Settings, str], Awaitable[list[str]]]
Handler = Callable[[Request], Awaitable[Response]]


async def _run_for_real(settings: Settings, sink: EventSink) -> RunReport:
    return await run_agent(settings, on_event=sink)


async def _list_devices(settings: Settings) -> list[tuple[str, str]]:
    return await AdbEngine(settings.adb_path, None, settings.adb_timeout_sec).devices()


async def _list_packages(settings: Settings, serial: str) -> list[str]:
    return await AdbEngine(settings.adb_path, serial, settings.adb_timeout_sec).installed_packages()


def clean_secret(name: str, raw: str) -> str:
    """Validate a pasted secret. Error messages name the variable, never the value."""
    # A pasted key often brings a line break or spaces along; a password keeps inner spaces.
    value = raw.strip() if name == "ANTHROPIC_API_KEY" else raw.strip("\r\n")
    if not value:
        raise PanelError(f"{name} is empty")
    if len(value) > MAX_SECRET_LEN:
        raise PanelError(f"{name} is longer than {MAX_SECRET_LEN} characters")
    if name in SECRET_PLACEHOLDERS.values():
        try:
            quote_for_input_text(value)  # whatever `input text` cannot type is refused now
        except AdbError as exc:
            raise PanelError(f"{name}: {exc}") from None
    elif not (value.isascii() and value.isprintable()):
        raise PanelError(f"{name} must be printable ASCII")
    return value


class PanelState:
    def __init__(
        self,
        *,
        env_file: Path,
        store: SecretStore,
        runner: Runner = _run_for_real,
        list_devices: DeviceLister = _list_devices,
        list_packages: PackageLister = _list_packages,
        token: str | None = None,
    ) -> None:
        self.env_file = env_file
        self.store = store
        self.token = token or secrets.token_urlsafe(32)
        self.hub = EventHub()
        self._runner = runner
        self._list_devices = list_devices
        self._list_packages = list_packages
        self._task: asyncio.Task[None] | None = None
        self.status = "idle"  # idle | running | stopping | finished
        self.run_id = 0
        self.demo = False
        self.report: dict[str, Any] | None = None

        self.values = {f.name: os.environ.get(f.name, "") for f in FIELDS}
        # Where each secret came from: environment (.env included), keyring, or panel.
        self.sources = {name: "environment" for name in PANEL_SECRETS if os.environ.get(name)}
        self.remembered: set[str] = set()
        self._load_remembered()
        self._set_status("idle")  # a page that connects always gets a status first

    def _load_remembered(self) -> None:
        """Secrets saved in the keyring fill the gaps; the environment and .env win."""
        if not self.store.available:
            return
        for name in PANEL_SECRETS:
            try:
                value = self.store.load(name)
            except PanelError as exc:
                log.warning("%s", exc)
                continue
            if not value:
                continue
            self.remembered.add(name)
            if name not in os.environ:
                os.environ[name] = value
                self.sources[name] = "keyring"

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def snapshot(self) -> dict[str, Any]:
        """Everything the page shows. Secrets appear only as names and flags."""
        defaults = Settings.from_mapping({})
        return {
            "version": __version__,
            "status": self.status,
            "run_id": self.run_id,
            "demo": self.demo,
            "report": self.report,
            "env_file": str(self.env_file),
            "keyring": {"available": self.store.available, "name": self.store.description},
            "secrets": [
                {
                    "name": name,
                    "label": SECRET_LABELS.get(name, name),
                    "help": help_text,
                    "set": bool(os.environ.get(name)),
                    "source": self.sources.get(name) if os.environ.get(name) else None,
                    "remembered": name in self.remembered,
                }
                for name, help_text in PANEL_SECRETS.items()
            ],
            "fields": [
                {
                    **asdict(f),
                    "value": self.values[f.name],
                    "default": _as_text(getattr(defaults, f.attr)),
                }
                for f in FIELDS
            ],
        }

    def _refuse_while_running(self) -> None:
        if self.running:
            raise Conflict("not while a run is in progress: stop it first")

    async def set_secrets(self, values: Mapping[str, object], remember: bool) -> list[str]:
        self._refuse_while_running()
        cleaned: dict[str, str] = {}
        for name, raw in values.items():
            if name not in PANEL_SECRETS:
                raise PanelError(f"unknown secret {name!r}")
            if not isinstance(raw, str):
                raise PanelError(f"{name} must be a string")
            if raw.strip():
                cleaned[name] = clean_secret(name, raw)
        if not cleaned:
            raise PanelError("nothing to save: paste a value first")
        if remember and not self.store.available:
            raise PanelError("no system keyring is available on this computer")

        for name, value in cleaned.items():
            os.environ[name] = value
            self.sources[name] = "panel"
            if remember:
                await asyncio.to_thread(self.store.save, name, value)
                self.remembered.add(name)
            elif name in self.remembered:
                # A value set for this session only: the old saved copy must not come back.
                await asyncio.to_thread(self.store.delete, name)
                self.remembered.discard(name)
        where = "the keyring" if remember else "memory only"
        log.info("Credentials set (%s): %s", where, ", ".join(cleaned))
        return list(cleaned)

    async def forget_secrets(self, names: object) -> None:
        self._refuse_while_running()
        if not isinstance(names, list) or not all(n in PANEL_SECRETS for n in names):
            raise PanelError("names must be a list of known secrets")
        for name in names:
            os.environ.pop(name, None)
            self.sources.pop(name, None)
            if name in self.remembered:
                await asyncio.to_thread(self.store.delete, name)
                self.remembered.discard(name)
        log.info("Credentials forgotten: %s", ", ".join(names) or "-")

    async def apply_settings(self, values: Mapping[str, object], save: bool) -> None:
        self._refuse_while_running()
        candidate = dict(self.values)
        for name, raw in values.items():
            known = FIELD_BY_NAME.get(name)
            if known is None:
                raise PanelError(f"unknown setting {name!r}")
            if not isinstance(raw, str):
                raise PanelError(f"{name} must be a string")
            if len(raw) > MAX_SETTING_LEN:
                raise PanelError(f"{name} is longer than {MAX_SETTING_LEN} characters")
            if known.kind != "textarea" and ("\n" in raw or "\r" in raw):
                raise PanelError(f"{name} must be a single line")
            candidate[name] = raw
        try:
            Settings.from_mapping(candidate)  # the CLI's own validation
        except ConfigError as exc:
            raise PanelError(str(exc)) from None
        self.values = candidate
        if save:
            await asyncio.to_thread(self._write_env_file)
            log.info("Settings saved to %s", self.env_file)

    def _write_env_file(self) -> None:
        """Write the settings, and only the settings, to .env. Other lines stay as they are."""
        present = dotenv_values(self.env_file) if self.env_file.exists() else {}
        for f in FIELDS:
            value = self.values[f.name].strip()
            if value:
                set_key(self.env_file, f.name, value, quote_mode="always")
            elif f.name in present:
                unset_key(self.env_file, f.name)

    def _discovery_settings(self) -> Settings:
        # Discovery also works while a required task description is still empty.
        names = ("ADB_PATH", "ADB_TIMEOUT_SEC")
        try:
            return Settings.from_mapping({name: self.values[name] for name in names})
        except ConfigError:
            return Settings.from_mapping({"ADB_PATH": self.values["ADB_PATH"]})

    async def devices(self) -> dict[str, Any]:
        try:
            found = await self._list_devices(self._discovery_settings())
        except AdbError as exc:
            return {"devices": [], "error": str(exc)}
        return {"devices": [{"serial": s, "state": st} for s, st in found], "error": None}

    async def packages(self, serial: str) -> dict[str, Any]:
        if not serial or len(serial) > MAX_SETTING_LEN or any(
            char.isspace() or char == "\0" for char in serial
        ):
            raise PanelError("Choose a device to list its apps")
        try:
            found = await self._list_packages(self._discovery_settings(), serial)
        except AdbError as exc:
            return {"packages": [], "error": SecretGuard.redact(str(exc))}
        return {
            "packages": [package for package in found if SecretGuard.redact(package) == package],
            "error": None,
        }

    def start_run(self) -> None:
        self._refuse_while_running()
        try:
            settings = Settings.from_mapping(self.values)
            settings.validate_for_run()
        except ConfigError as exc:
            raise PanelError(str(exc)) from None
        if settings.credentials_enabled and (missing := missing_secrets()):
            raise PanelError(f"set these credentials first: {', '.join(missing)}")

        logging.getLogger().setLevel(settings.log_level)
        self._start(partial(self._runner, settings), demo=False)

    def start_demo(self) -> None:
        self._refuse_while_running()
        self._start(replay_demo, demo=True)

    def _start(self, runner: Callable[[EventSink], Awaitable[RunReport]], *, demo: bool) -> None:
        self.hub.clear_run()
        self.run_id += 1
        self.report = None
        self.demo = demo
        self._set_status("running")
        self._task = asyncio.create_task(self._run(runner))
        self._task.add_done_callback(self._finish_early_stop)

    async def _run(self, runner: Callable[[EventSink], Awaitable[RunReport]]) -> None:
        log.info("%s started from the control panel", "Demo replay" if self.demo else "Run")
        try:
            report = await runner(self.hub.publish_run_event)
        except asyncio.CancelledError:
            # We are the only ones who cancel this task: the device was cleaned up on the way.
            self._finish_stopped()
            return
        except Exception as exc:
            log.exception("The run crashed")
            report = RunReport(EXIT_NOT_COMPLETED, f"Internal error: {type(exc).__name__}")
        self._finish(report, stopped=False)

    def _finish_early_stop(self, task: asyncio.Task[None]) -> None:
        if task is self._task and task.cancelled():
            self._finish_stopped()

    def _finish_stopped(self) -> None:
        message = "Demo replay stopped" if self.demo else "Stopped from the control panel"
        log.info("%s", message)
        self._finish(RunReport(EXIT_NOT_COMPLETED, message), stopped=True)

    def _finish(self, report: RunReport, *, stopped: bool) -> None:
        self.report = {
            "exit_code": report.exit_code,
            "message": SecretGuard.redact(report.message),
            "success": report.exit_code == 0,
            "stopped": stopped,
        }
        self._set_status("finished")

    def stop_run(self) -> None:
        if self._task is not None and not self._task.done() and self.status == "running":
            self._set_status("stopping")
            self._task.cancel()

    def _set_status(self, status: str) -> None:
        self.status = status
        self.hub.publish(
            {
                "kind": "status",
                "status": status,
                "run_id": self.run_id,
                "report": self.report,
                "demo": self.demo,
            }
        )

    async def shutdown(self) -> None:
        self.hub.close()
        if self._task is not None and not self._task.done():
            self.stop_run()
            await asyncio.gather(self._task, return_exceptions=True)


def _as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


# --- HTTP -------------------------------------------------------------------------------------


class SecurityHeaders:
    """Adds the security headers to every response, the event stream included."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for key, value in SECURITY_HEADERS.items():
                    headers.setdefault(key, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _asset(name: str) -> str:
    return (resources.files("vision_android_agent") / "panel_assets" / name).read_text("utf-8")


async def _json_object(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        raise PanelError("the body must be JSON") from None
    if not isinstance(body, dict):
        raise PanelError("the body must be a JSON object")
    return body


def create_app(state: PanelState, port: int) -> Starlette:
    cookie_name = f"vaa_panel_{port}"
    expected_token = state.token.encode()

    def authorized(request: Request) -> bool:
        return secrets.compare_digest(request.cookies.get(cookie_name, "").encode(), expected_token)

    def same_origin(request: Request) -> bool:
        origin = request.headers.get("origin")
        return origin is None or origin == f"http://{request.headers.get('host', '')}"

    def api(handler: Handler, *, mutate: bool = False) -> Handler:
        async def endpoint(request: Request) -> Response:
            if not authorized(request):
                return JSONResponse(
                    {"error": "open the link printed in the terminal to unlock the panel"}, 401
                )
            if mutate:
                if not same_origin(request):
                    return JSONResponse({"error": "cross-origin request refused"}, 403)
                content_type = request.headers.get("content-type", "").split(";")[0].strip()
                if content_type != "application/json":
                    return JSONResponse({"error": "JSON only"}, 415)
            try:
                return await handler(request)
            except PanelError as exc:
                return JSONResponse({"error": str(exc)}, exc.status_code)

        return endpoint

    html, css, js = _asset("panel.html"), _asset("panel.css"), _asset("panel.js")
    icon = _asset("favicon.svg")

    async def page(request: Request) -> Response:
        token = request.query_params.get("token")
        if token is not None:
            # Trade the link's token for a cookie, and drop the token from the address bar.
            response = RedirectResponse("/", status_code=303)
            if secrets.compare_digest(token.encode(), expected_token):
                response.set_cookie(
                    cookie_name, state.token, httponly=True, samesite="strict", path="/"
                )
            return response
        return HTMLResponse(html)

    async def stylesheet(request: Request) -> Response:
        return Response(css, media_type="text/css")

    async def script(request: Request) -> Response:
        return Response(js, media_type="text/javascript")

    async def favicon(request: Request) -> Response:
        return Response(icon, media_type="image/svg+xml")

    async def get_state(request: Request) -> Response:
        return JSONResponse(state.snapshot())

    async def post_secrets(request: Request) -> Response:
        body = await _json_object(request)
        values = body.get("values")
        if not isinstance(values, dict):
            raise PanelError("values must be an object")
        saved = await state.set_secrets(values, remember=body.get("remember") is True)
        return JSONResponse({"saved": saved, "state": state.snapshot()})

    async def post_forget(request: Request) -> Response:
        body = await _json_object(request)
        await state.forget_secrets(body.get("names"))
        return JSONResponse({"state": state.snapshot()})

    async def post_settings(request: Request) -> Response:
        body = await _json_object(request)
        values = body.get("values")
        if not isinstance(values, dict):
            raise PanelError("values must be an object")
        await state.apply_settings(values, save=body.get("save") is True)
        return JSONResponse({"state": state.snapshot()})

    async def get_devices(request: Request) -> Response:
        return JSONResponse(await state.devices())

    async def get_packages(request: Request) -> Response:
        return JSONResponse(await state.packages(request.query_params.get("serial", "")))

    async def post_run(request: Request) -> Response:
        await _json_object(request)
        state.start_run()
        return JSONResponse({"state": state.snapshot()}, 202)

    async def post_demo(request: Request) -> Response:
        await _json_object(request)
        state.start_demo()
        return JSONResponse({"state": state.snapshot()}, 202)

    async def post_stop(request: Request) -> Response:
        await _json_object(request)
        state.stop_run()
        return JSONResponse({"state": state.snapshot()}, 202)

    async def events(request: Request) -> Response:
        return StreamingResponse(
            state.hub.subscribe(),
            media_type="text/event-stream",
            headers={"x-accel-buffering": "no"},
        )

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        state.hub.attach(asyncio.get_running_loop())
        try:
            yield
        finally:
            # Stops a run that is still going: the device setting is restored on the way out.
            await state.shutdown()

    return Starlette(
        routes=[
            Route("/", page),
            Route("/panel.css", stylesheet),
            Route("/panel.js", script),
            Route("/favicon.svg", favicon),
            Route("/api/state", api(get_state)),
            Route("/api/secrets", api(post_secrets, mutate=True), methods=["POST"]),
            Route("/api/secrets/forget", api(post_forget, mutate=True), methods=["POST"]),
            Route("/api/settings", api(post_settings, mutate=True), methods=["POST"]),
            Route("/api/devices", api(get_devices)),
            Route("/api/packages", api(get_packages)),
            Route("/api/run", api(post_run, mutate=True), methods=["POST"]),
            Route("/api/demo", api(post_demo, mutate=True), methods=["POST"]),
            Route("/api/stop", api(post_stop, mutate=True), methods=["POST"]),
            Route("/api/events", api(events)),
        ],
        middleware=[
            Middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS),
            Middleware(SecurityHeaders),
        ],
        lifespan=lifespan,
    )


# --- Entry point ------------------------------------------------------------------------------


class _PanelServer(uvicorn.Server):
    """Ends the event streams on Ctrl+C, so shutdown does not wait for open pages."""

    def __init__(self, config: uvicorn.Config, hub: EventHub) -> None:
        super().__init__(config)
        self._hub = hub

    def handle_exit(self, sig: int, frame: Any) -> None:
        self._hub.close_threadsafe()
        super().handle_exit(sig, frame)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="vision-android-agent-panel",
        description="Local control panel for vision-android-agent (127.0.0.1 only).",
    )
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help="port on 127.0.0.1; 0 picks a free one"
    )
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser")
    args = parser.parse_args(argv)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((HOST, args.port))
        sock.listen()
    except OSError as exc:
        sock.close()
        print(f"Cannot listen on {HOST}:{args.port}: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    port = sock.getsockname()[1]

    token = secrets.token_urlsafe(32)
    url = f"http://{HOST}:{port}/?token={token}"
    print(
        f"Control panel: {url}\n(the link works until this process stops; Ctrl+C to quit)",
        flush=True,  # stdout is block-buffered when it is not a terminal
    )
    if not args.no_browser:
        # Before .env and the keyring are loaded: a browser started from here inherits this
        # process's environment, and it must not inherit the secrets. The socket already
        # listens, so the browser's first request waits for the server instead of failing.
        webbrowser.open(url)

    env_file = Path.cwd() / ".env"
    load_dotenv(env_file)  # variables already set in the environment win over .env
    state = PanelState(env_file=env_file, store=KeyringStore(), token=token)
    try:
        level = Settings.from_mapping(state.values).log_level
    except ConfigError:
        level = "INFO"
    configure_logging(level, HubLogHandler(state.hub))

    config = uvicorn.Config(
        create_app(state, port),
        log_config=None,
        access_log=False,  # access lines would carry the one-time token
        timeout_graceful_shutdown=3,
    )
    asyncio.run(_PanelServer(config, state.hub).serve(sockets=[sock]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
