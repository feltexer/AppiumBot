"""The control panel over HTTP and its event hub: no browser, no device."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import Callable, Iterator
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest
from dotenv import dotenv_values
from starlette.testclient import TestClient

from tests.helpers import blank_png
from vision_android_agent.adb import AdbError
from vision_android_agent.config import SENSITIVE_ENV, Settings
from vision_android_agent.orchestrator import ActionEvent, EventSink, ScreenEvent
from vision_android_agent.panel import (
    FIELD_BY_NAME,
    FIELDS,
    PANEL_SECRETS,
    QUEUE_SIZE,
    EventHub,
    HubLogHandler,
    PanelState,
    create_app,
)
from vision_android_agent.runner import RunReport
from vision_android_agent.screen import encode_frame

TOKEN = "test-token-0123456789"
BASE_URL = "http://127.0.0.1:8765"
API_KEY = "sk-ant-api03-test-key"
LOGIN = "alice@example.com"
PASSWORD = "S3cr3t P'w$d!"


class MemoryStore:
    """A keyring in a dict."""

    def __init__(self, available: bool = True) -> None:
        self.values: dict[str, str] = {}
        self._available = available

    @property
    def available(self) -> bool:
        return self._available

    @property
    def description(self) -> str:
        return "test keyring"

    def load(self, name: str) -> str | None:
        return self.values.get(name)

    def save(self, name: str, value: str) -> None:
        self.values[name] = value

    def delete(self, name: str) -> None:
        self.values.pop(name, None)


@pytest.fixture(autouse=True)
def isolated_environment() -> Iterator[None]:
    """The panel writes os.environ directly: give every test a clean one and put it back."""
    saved = dict(os.environ)
    for name in [*SENSITIVE_ENV, *FIELD_BY_NAME]:
        os.environ.pop(name, None)
    yield
    os.environ.clear()
    os.environ.update(saved)


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore()


@pytest.fixture
def make_state(tmp_path: Path, store: MemoryStore) -> Callable[..., PanelState]:
    def factory(**overrides: Any) -> PanelState:
        options: dict[str, Any] = {"env_file": tmp_path / ".env", "store": store, "token": TOKEN}
        options.update(overrides)
        return PanelState(**options)

    return factory


def open_panel(state: PanelState, *, unlock: bool = True) -> TestClient:
    client = TestClient(create_app(state, port=8765), base_url=BASE_URL)
    if unlock:
        response = client.get(f"/?token={TOKEN}", follow_redirects=False)
        assert response.status_code == 303
    return client


def set_credentials(client: TestClient, **extra: Any) -> None:
    response = client.post(
        "/api/secrets", json={"values": {"APP_LOGIN": LOGIN, "APP_PASSWORD": PASSWORD}, **extra}
    )
    assert response.status_code == 200, response.text


def wait_for_status(client: TestClient, status: str) -> dict[str, Any]:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state: dict[str, Any] = client.get("/api/state").json()
        if state["status"] == status:
            return state
        time.sleep(0.02)
    raise AssertionError(f"the panel never reached {status!r}")


# --- Access control ---------------------------------------------------------------------------


def test_the_api_is_locked_until_the_link_is_opened(make_state: Callable[..., PanelState]) -> None:
    with open_panel(make_state(), unlock=False) as client:
        assert client.get("/api/state").status_code == 401
        assert client.get("/api/packages?serial=emulator-5554").status_code == 401
        assert client.get("/").status_code == 200  # the page itself holds nothing
        icon = client.get("/favicon.svg")
        assert icon.status_code == 200
        assert icon.headers["content-type"].startswith("image/svg+xml")

        wrong = client.get("/?token=guess", follow_redirects=False)
        assert wrong.status_code == 303 and "set-cookie" not in wrong.headers
        assert client.get("/api/state").status_code == 401

        right = client.get(f"/?token={TOKEN}", follow_redirects=False)
        assert right.headers["location"] == "/"  # the token leaves the address bar
        cookie = right.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie
        assert client.get("/api/state").status_code == 200


def test_a_foreign_host_name_is_refused(make_state: Callable[..., PanelState]) -> None:
    # DNS rebinding: a hostile name that resolves to 127.0.0.1 still carries its own Host.
    with open_panel(make_state()) as client:
        response = client.get("/api/state", headers={"host": "evil.example:8765"})

    assert response.status_code == 400


def test_cross_origin_and_non_json_writes_are_refused(
    make_state: Callable[..., PanelState],
) -> None:
    with open_panel(make_state()) as client:
        foreign = client.post("/api/run", json={}, headers={"origin": "http://evil.example"})
        form = client.post("/api/run", content=b"x=1", headers={"content-type": "text/plain"})
        same = client.post("/api/stop", json={}, headers={"origin": BASE_URL})

    assert foreign.status_code == 403
    assert form.status_code == 415
    assert same.status_code == 202


def test_every_response_carries_the_security_headers(
    make_state: Callable[..., PanelState],
) -> None:
    with open_panel(make_state()) as client:
        for path in ("/", "/panel.js", "/favicon.svg", "/api/state"):
            headers = client.get(path).headers
            assert "frame-ancestors 'none'" in headers["content-security-policy"]
            assert "script-src 'self'" in headers["content-security-policy"]
            assert headers["x-frame-options"] == "DENY"
            assert headers["cache-control"] == "no-store"


# --- Credentials ------------------------------------------------------------------------------


def test_secrets_are_write_only(make_state: Callable[..., PanelState]) -> None:
    with open_panel(make_state()) as client:
        response = client.post(
            "/api/secrets",
            json={
                "values": {
                    "APP_LOGIN": LOGIN,
                    "APP_PASSWORD": PASSWORD + "\r\n",  # pasted with a line break
                    "ANTHROPIC_API_KEY": f"  {API_KEY}\n",
                }
            },
        )
        state_text = client.get("/api/state").text

    assert response.status_code == 200
    assert os.environ["APP_LOGIN"] == LOGIN
    assert os.environ["APP_PASSWORD"] == PASSWORD  # inner spaces kept, the line break dropped
    assert os.environ["ANTHROPIC_API_KEY"] == API_KEY
    for value in (LOGIN, PASSWORD, API_KEY):
        assert value not in response.text
        assert value not in state_text
    secrets = {s["name"]: s for s in json.loads(state_text)["secrets"]}
    assert secrets["APP_PASSWORD"] == {
        "name": "APP_PASSWORD",
        "label": "App password",
        "help": "Typed where the model asks for $SECRET_PASSWORD.",
        "set": True,
        "source": "panel",
        "remembered": False,
    }


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("APP_PASSWORD", "пароль-123", "printable ASCII only"),
        ("APP_PASSWORD", "100%sure", "'%s'"),
        ("ANTHROPIC_API_KEY", "sk-ant\tkey", "printable ASCII"),
        ("APP_SECRET", "whatever", "unknown secret"),
    ],
)
def test_a_value_the_agent_cannot_use_is_refused_without_echo(
    make_state: Callable[..., PanelState], name: str, value: str, message: str
) -> None:
    with open_panel(make_state()) as client:
        response = client.post("/api/secrets", json={"values": {name: value}})

    assert response.status_code == 400
    assert message in response.json()["error"]
    assert value not in response.text
    assert name not in os.environ


def test_remember_saves_to_the_keyring_and_the_next_start_loads_it(
    make_state: Callable[..., PanelState], store: MemoryStore
) -> None:
    with open_panel(make_state()) as client:
        set_credentials(client, remember=True)
    assert store.values == {"APP_LOGIN": LOGIN, "APP_PASSWORD": PASSWORD}

    del os.environ["APP_LOGIN"], os.environ["APP_PASSWORD"]  # a new process
    restarted = make_state()

    assert os.environ["APP_PASSWORD"] == PASSWORD
    assert restarted.sources == {"APP_LOGIN": "keyring", "APP_PASSWORD": "keyring"}
    assert restarted.remembered == {"APP_LOGIN", "APP_PASSWORD"}


def test_the_environment_wins_over_the_keyring(
    make_state: Callable[..., PanelState], store: MemoryStore
) -> None:
    store.values["APP_PASSWORD"] = "saved-password"
    os.environ["APP_PASSWORD"] = "env-password"

    state = make_state()

    assert os.environ["APP_PASSWORD"] == "env-password"
    assert state.sources["APP_PASSWORD"] == "environment"


def test_a_session_only_value_removes_the_saved_copy(
    make_state: Callable[..., PanelState], store: MemoryStore
) -> None:
    store.values["APP_PASSWORD"] = "old-password"
    with open_panel(make_state()) as client:
        response = client.post(
            "/api/secrets", json={"values": {"APP_PASSWORD": "new-password"}, "remember": False}
        )

    assert response.status_code == 200
    assert store.values == {}  # the old value must not come back on the next start
    assert os.environ["APP_PASSWORD"] == "new-password"


def test_forget_clears_the_process_and_the_keyring(
    make_state: Callable[..., PanelState], store: MemoryStore
) -> None:
    with open_panel(make_state()) as client:
        set_credentials(client, remember=True)
        response = client.post("/api/secrets/forget", json={"names": ["APP_PASSWORD"]})

    assert response.status_code == 200
    assert "APP_PASSWORD" not in os.environ
    assert store.values == {"APP_LOGIN": LOGIN}


def test_remember_without_a_keyring_is_refused(make_state: Callable[..., PanelState]) -> None:
    with open_panel(make_state(store=MemoryStore(available=False))) as client:
        response = client.post(
            "/api/secrets", json={"values": {"APP_PASSWORD": PASSWORD}, "remember": True}
        )

    assert response.status_code == 400
    assert "keyring" in response.json()["error"]
    assert "APP_PASSWORD" not in os.environ


# --- Settings ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"MAX_STEPS": "0"}, r"MAX_STEPS must be in [1, 500]"),
        ({"BOT_EFFORT": "extreme"}, "BOT_EFFORT must be one of"),
        ({"APP_PACKAGE": "com.example\nAPP_PASSWORD=x"}, "single line"),
        ({"APP_PASSWORD": "x"}, "unknown setting"),  # secrets never go through settings
    ],
)
def test_settings_are_validated_with_the_cli_rules(
    make_state: Callable[..., PanelState], values: dict[str, str], message: str
) -> None:
    state = make_state()
    with open_panel(state) as client:
        response = client.post("/api/settings", json={"values": values})

    assert response.status_code == 400
    assert message in response.json()["error"]
    assert state.values["MAX_STEPS"] == ""  # nothing applied


def test_save_writes_the_settings_and_never_a_secret(
    make_state: Callable[..., PanelState], tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("# my notes\nAPP_PASSWORD=from-file\nMAX_STEPS=40\nLOG_LEVEL=DEBUG\n")
    os.environ["MAX_STEPS"] = "40"
    os.environ["LOG_LEVEL"] = "DEBUG"
    goal = "Open the app.\nIt's the 'Settings' screen we want."

    with open_panel(make_state()) as client:
        set_credentials(client)
        response = client.post(
            "/api/settings",
            json={"values": {"MAX_STEPS": "12", "TASK_GOAL": goal, "LOG_LEVEL": ""}, "save": True},
        )

    assert response.status_code == 200
    text = env_file.read_text()
    assert text.startswith("# my notes\nAPP_PASSWORD=from-file\n")  # other lines untouched
    assert LOGIN not in text and PASSWORD not in text
    saved = dotenv_values(env_file)
    assert saved["MAX_STEPS"] == "12"
    assert saved["TASK_GOAL"] == goal
    assert "LOG_LEVEL" not in saved  # blank: back to the default


def test_the_form_describes_every_setting(make_state: Callable[..., PanelState]) -> None:
    os.environ["BOT_EFFORT"] = "high"
    with open_panel(make_state()) as client:
        form = {f["name"]: f for f in client.get("/api/state").json()["fields"]}

    assert form["BOT_EFFORT"]["value"] == "high"
    assert form["BOT_EFFORT"]["default"] == "medium"
    assert form["BOT_EFFORT"]["options"] == ["low", "medium", "high", "xhigh", "max"]
    assert form["BOT_FALLBACKS"]["default"] == "true"
    assert form["ADB_SERIAL"]["kind"] == "device"
    assert form["BOT_MODEL"]["kind"] == "choice"
    assert form["BOT_MODEL"]["default"] in form["BOT_MODEL"]["options"]
    assert form["APP_PACKAGE"]["kind"] == "choice"


def test_every_setting_has_a_form_field() -> None:
    assert {f.attr for f in FIELDS} == {f.name for f in fields(Settings)}


def test_the_panel_covers_every_sensitive_variable() -> None:
    assert set(PANEL_SECRETS) == set(SENSITIVE_ENV)


def test_devices_come_from_adb(make_state: Callable[..., PanelState]) -> None:
    async def lister(settings: Settings) -> list[tuple[str, str]]:
        assert settings.adb_path == "/opt/adb"
        return [("emulator-5554", "device"), ("R58M", "unauthorized")]

    os.environ["ADB_PATH"] = "/opt/adb"
    with open_panel(make_state(list_devices=lister)) as client:
        data = client.get("/api/devices").json()

    assert data == {
        "devices": [
            {"serial": "emulator-5554", "state": "device"},
            {"serial": "R58M", "state": "unauthorized"},
        ],
        "error": None,
    }


def test_installed_apps_come_from_the_selected_device(
    make_state: Callable[..., PanelState],
) -> None:
    async def lister(settings: Settings, serial: str) -> list[str]:
        assert settings.adb_path == "/opt/adb"
        assert settings.adb_timeout_sec == 9
        assert serial == "192.0.2.10:5555"
        return ["com.android.settings", "com.example.demo"]

    os.environ.update(ADB_PATH="/opt/adb", ADB_TIMEOUT_SEC="9", TASK_SKILL="search")
    with open_panel(make_state(list_packages=lister)) as client:
        assert client.get("/api/packages").status_code == 400
        response = client.get("/api/packages", params={"serial": "192.0.2.10:5555"})

    assert response.status_code == 200
    assert response.json() == {
        "packages": ["com.android.settings", "com.example.demo"],
        "error": None,
    }


def test_app_discovery_errors_are_redacted(make_state: Callable[..., PanelState]) -> None:
    async def lister(_settings: Settings, _serial: str) -> list[str]:
        raise AdbError(f"Device disconnected: {API_KEY}")

    os.environ["ANTHROPIC_API_KEY"] = API_KEY
    with open_panel(make_state(list_packages=lister)) as client:
        data = client.get("/api/packages?serial=emulator-5554").json()

    assert data == {"packages": [], "error": "Device disconnected: <redacted>"}


# --- Runs -------------------------------------------------------------------------------------


def frame() -> Any:
    return encode_frame(blank_png(1080, 2400), 1568)


def test_a_run_reports_its_result(make_state: Callable[..., PanelState]) -> None:
    seen: list[Settings] = []

    async def runner(settings: Settings, sink: EventSink) -> RunReport:
        seen.append(settings)
        sink(ScreenEvent(frame()))
        sink(ActionEvent(1, 7, "finish_task()", (), "Done."))
        return RunReport(0, "SUCCESS after 1 steps (the agent reported the task as complete)")

    state = make_state(runner=runner)
    with open_panel(state) as client:
        set_credentials(client)
        client.post("/api/settings", json={"values": {"MAX_STEPS": "7", "APP_PACKAGE": "com.test"}})
        started = client.post("/api/run", json={})
        finished = wait_for_status(client, "finished")

    assert started.status_code == 202
    assert started.json()["state"]["run_id"] == finished["run_id"] == 1
    assert seen[0].max_steps == 7
    assert finished["report"] == {
        "exit_code": 0,
        "message": "SUCCESS after 1 steps (the agent reported the task as complete)",
        "success": True,
        "stopped": False,
    }
    assert set(state.hub._latest) == {"status", "screen", "action"}


def test_a_run_needs_the_credentials(make_state: Callable[..., PanelState]) -> None:
    os.environ["APP_PACKAGE"] = "com.test"
    with open_panel(make_state()) as client:
        response = client.post("/api/run", json={})

    assert response.status_code == 400
    assert "APP_LOGIN, APP_PASSWORD" in response.json()["error"]


def test_a_credential_run_needs_the_app_package(make_state: Callable[..., PanelState]) -> None:
    with open_panel(make_state()) as client:
        set_credentials(client)
        response = client.post("/api/run", json={})

    assert response.status_code == 400
    assert "APP_PACKAGE is required" in response.json()["error"]


def test_demo_is_an_authenticated_replay_independent_of_live_run_settings(
    make_state: Callable[..., PanelState],
) -> None:
    async def runner(settings: Settings, sink: EventSink) -> RunReport:
        pytest.fail("The demo must not start a live runner")

    os.environ["TASK_SKILL"] = "search"  # invalid for a live run until the user enters a goal
    state = make_state(runner=runner)
    with open_panel(state, unlock=False) as client:
        assert client.post("/api/demo", json={}).status_code == 401
        client.get(f"/?token={TOKEN}")
        assert client.post(
            "/api/demo", json={}, headers={"Origin": "https://example.com"}
        ).status_code == 403
        assert client.post("/api/demo", json={}).status_code == 202
        assert client.post("/api/demo", json={}).status_code == 409
        assert client.post("/api/run", json={}).status_code == 409
        client.post("/api/stop", json={})
        finished = wait_for_status(client, "finished")

    assert finished["demo"] is True
    assert finished["report"]["stopped"] is True
    assert finished["report"]["message"] == "Demo replay stopped"


def test_a_selected_skill_is_saved_and_started_without_credentials(
    make_state: Callable[..., PanelState], tmp_path: Path
) -> None:
    seen: list[Settings] = []

    async def runner(settings: Settings, sink: EventSink) -> RunReport:
        seen.append(settings)
        return RunReport(0, "Done")

    settings = {"TASK_SKILL": "open-screen", "TASK_GOAL": "Open Notifications"}
    with open_panel(make_state(runner=runner)) as client:
        saved = client.post("/api/settings", json={"values": settings, "save": True})
        started = client.post("/api/run", json={})
        wait_for_status(client, "finished")

    assert saved.status_code == 200
    assert dotenv_values(tmp_path / ".env") == settings
    assert started.status_code == 202
    assert seen[0].task_skill == "open-screen"
    assert seen[0].task_goal.endswith("Open Notifications")


def test_stop_cancels_the_run_and_changes_wait_for_it(
    make_state: Callable[..., PanelState],
) -> None:
    cancelled: list[bool] = []

    async def runner(settings: Settings, sink: EventSink) -> RunReport:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)  # run_agent restores the device here
            raise
        raise AssertionError("unreachable")

    os.environ["APP_PACKAGE"] = "com.test"
    with open_panel(make_state(runner=runner)) as client:
        set_credentials(client)
        client.post("/api/run", json={})
        wait_for_status(client, "running")

        busy = [
            client.post("/api/run", json={}),
            client.post("/api/secrets", json={"values": {"APP_PASSWORD": "other"}}),
            client.post("/api/settings", json={"values": {"MAX_STEPS": "5"}}),
        ]
        client.post("/api/stop", json={})
        finished = wait_for_status(client, "finished")

    assert [r.status_code for r in busy] == [409, 409, 409]
    assert os.environ["APP_PASSWORD"] == PASSWORD
    assert cancelled == [True]
    assert finished["report"]["stopped"] is True
    assert finished["report"]["success"] is False


def test_closing_the_panel_stops_a_run(make_state: Callable[..., PanelState]) -> None:
    cancelled: list[bool] = []

    async def runner(settings: Settings, sink: EventSink) -> RunReport:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)
        raise AssertionError("unreachable")

    os.environ["APP_PACKAGE"] = "com.test"
    with open_panel(make_state(runner=runner)) as client:
        set_credentials(client)
        client.post("/api/run", json={})
        wait_for_status(client, "running")

    assert cancelled == [True]


def test_a_crashing_run_is_reported_without_its_details(
    make_state: Callable[..., PanelState],
) -> None:
    async def runner(settings: Settings, sink: EventSink) -> RunReport:
        raise KeyError(PASSWORD)

    os.environ["APP_PACKAGE"] = "com.test"
    with open_panel(make_state(runner=runner)) as client:
        set_credentials(client)
        client.post("/api/run", json={})
        finished = wait_for_status(client, "finished")

    assert finished["report"]["message"] == "Internal error: KeyError"


# --- The event hub ----------------------------------------------------------------------------


def payload(message: str) -> dict[str, Any]:
    assert message.startswith("data: ") and message.endswith("\n\n")
    data: dict[str, Any] = json.loads(message[len("data: ") :])
    return data


async def test_a_page_gets_the_current_picture_first() -> None:
    hub = EventHub()
    hub.attach(asyncio.get_running_loop())
    hub.publish({"kind": "status", "status": "running", "report": None})
    hub.publish({"kind": "log", "message": "one"})
    hub.publish_run_event(ScreenEvent(frame()))
    hub.publish_run_event(ActionEvent(1, 30, "tap_coordinates(x=1, y=2)", ((1, 2),), ""))

    stream = hub.subscribe()
    replay = [payload(await anext(stream)) for _ in range(4)]
    hub.publish({"kind": "log", "message": "two"})
    live = payload(await anext(stream))
    hub.close()

    assert [m["kind"] for m in replay] == ["status", "log", "screen", "action"]
    assert replay[2]["image"].startswith("data:image/png;base64,")
    assert (replay[2]["width"], replay[2]["height"], replay[2]["device"]) == (
        705,
        1568,
        [1080, 2400],
    )
    assert replay[3]["points"] == [[1, 2]]
    assert live["message"] == "two"
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


async def test_a_new_screenshot_drops_the_old_action() -> None:
    hub = EventHub()
    hub.publish_run_event(ActionEvent(1, 30, "press_key(key='BACK')", (), ""))
    hub.publish_run_event(ScreenEvent(frame()))

    assert "action" not in hub._latest


async def test_a_slow_page_loses_old_events_and_the_run_never_waits() -> None:
    hub = EventHub()
    hub.publish({"kind": "status", "status": "running", "report": None})
    stream = hub.subscribe()
    await anext(stream)  # registered

    for i in range(QUEUE_SIZE + 10):
        hub.publish({"kind": "log", "message": str(i)})

    assert payload(await anext(stream))["message"] == "10"
    hub.close()


async def test_log_lines_reach_the_page_redacted() -> None:
    os.environ["APP_PASSWORD"] = PASSWORD
    os.environ["ANTHROPIC_API_KEY"] = API_KEY
    hub = EventHub()
    hub.attach(asyncio.get_running_loop())
    logger = logging.getLogger("tests.panel")
    handler = HubLogHandler(hub)
    logger.addHandler(handler)
    try:
        logger.warning("typed %s with %s", PASSWORD, API_KEY)
    finally:
        logger.removeHandler(handler)

    [line] = [payload(m) for m in hub._log]
    assert line["message"] == "typed <redacted> with <redacted>"
    assert line["level"] == "WARNING"
