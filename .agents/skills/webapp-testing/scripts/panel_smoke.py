"""Exercise the local control panel with Playwright and a scripted Android run."""

from __future__ import annotations

import argparse
import asyncio
import os
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from playwright.async_api import Page, async_playwright, expect

from vision_android_agent.config import Settings
from vision_android_agent.orchestrator import ActionEvent, EventSink, ResultEvent, ScreenEvent
from vision_android_agent.panel import FIELD_BY_NAME, HOST, PANEL_SECRETS, PanelState, create_app
from vision_android_agent.runner import EXIT_SUCCESS, RunReport
from vision_android_agent.screen import encode_frame

REPO_ROOT = Path(__file__).resolve().parents[4]


def make_state(env_file: Path, advance: asyncio.Event, finish: asyncio.Event) -> PanelState:
    # The script lives outside the tests package. Reuse its in-memory fixture and frame.
    sys.path.insert(0, str(REPO_ROOT))
    from tests.helpers import blank_png
    from tests.test_panel import MemoryStore

    frame = encode_frame(blank_png(640, 1280), 640)
    live_frame = encode_frame(blank_png(600, 1280), 640)

    async def devices(_settings: Settings) -> list[tuple[str, str]]:
        return [("playwright-device", "device"), ("other-device", "device")]

    async def packages(_settings: Settings, serial: str) -> list[str]:
        if serial == "playwright-device":
            return ["com.android.settings", "com.example.shop"]
        return ["com.example.other"]

    async def runner(settings: Settings, sink: EventSink) -> RunReport:
        assert settings.task_goal.endswith("Search for blue shoes")
        sink(ScreenEvent(frame))
        sink(
            ActionEvent(
                1, settings.max_steps, "tap_coordinates(x=120, y=195)", ((120, 195),), "Demo tap"
            )
        )
        sink(ResultEvent(1, "Tapped (120, 195)", False))
        await advance.wait()
        sink(ScreenEvent(frame))
        sink(
            ActionEvent(
                2, settings.max_steps, "swipe(x1=0, y1=0, x2=319, y2=639)",
                ((0, 0), (319, 639)), "Swipe across the frame",
            )
        )
        sink(ResultEvent(2, "Swiped across the screen", False))
        sink(ScreenEvent(live_frame))
        await finish.wait()
        return RunReport(EXIT_SUCCESS, "Demo run completed")

    state = PanelState(
        env_file=env_file,
        store=MemoryStore(),
        runner=runner,
        list_devices=devices,
        list_packages=packages,
    )
    state.values["TASK_SKILL"] = "search"
    state.values["TASK_GOAL"] = "Search Android Settings for font size."
    state.values["BOT_MODEL"] = "my-pinned-claude-model"
    return state


async def check_demo(page: Page, *, stop: bool, screenshots: Path | None) -> None:
    demo = page.get_by_role("button", name="Try demo")
    run = page.get_by_role("button", name="Run", exact=True)
    stop_button = page.get_by_role("button", name="Stop", exact=True)
    status = page.locator("#status-label")
    screen = page.get_by_role("region", name="Device screen")
    activity = page.get_by_role("region", name="Run activity")
    back = screen.get_by_role("button", name="Back to live")
    await expect(run).to_be_enabled()
    await expect(back).to_be_disabled()
    await demo.click()
    await expect(status).to_have_text("Playing demo")
    await expect(run).to_be_hidden()
    await expect(stop_button).to_be_enabled()
    await expect(
        screen.get_by_text("Scripted replay · Sign in and add a red backpack to the cart")
    ).to_be_visible()
    await expect(screen.get_by_role("img", name="Device screenshot")).to_have_js_property(
        "naturalWidth", 432
    )
    await expect(screen.locator(".marker")).to_be_visible()
    if screenshots is not None and not stop:
        await page.screenshot(path=screenshots / "demo-1-tap.png", animations="disabled")

    first_step = activity.get_by_role("button", name="Step 1 Tap", exact=True)
    thumbnail = activity.get_by_role("button", name="View screenshot for step 1")
    first_src = await thumbnail.locator("img").get_attribute("src")
    assert first_src is not None
    if stop:
        await first_step.click()
    else:
        await first_step.press("Enter")
    first_shot = screen.get_by_role("img", name="Step 1 screenshot", exact=True)
    await expect(first_step).to_have_attribute("aria-pressed", "true")
    await expect(first_shot).to_have_attribute("src", first_src)
    await expect(first_shot).to_be_in_viewport(ratio=1)
    await expect(back).to_be_enabled()
    await expect(screen.locator("#step-position")).to_contain_text("Step 1 /")

    if stop:
        if screenshots is not None:
            await screen.evaluate("(panel) => panel.scrollIntoView({block: 'start'})")
            await page.screenshot(
                path=screenshots / "step-selected-narrow.png", animations="disabled"
            )
        await stop_button.click()
        await expect(status).to_have_text("Stopped")
    else:
        await expect(
            page.get_by_text("Typed $SECRET_LOGIN (the real value was injected).", exact=True)
        ).to_be_visible()
        await expect(status).to_have_text("Demo complete", timeout=35_000)
        await expect(page.locator("#steps-count")).to_have_text("11")
        await expect(page.locator("#status-count")).to_have_text("· 11 steps")
        await expect(screen.locator("#step-position")).to_have_text("Step 1 / 11")
        await expect(page.locator("#run-report")).to_contain_text("11 steps")
        await expect(first_shot).to_have_attribute("src", first_src)
        await expect(screen.locator(".marker")).to_be_visible()
        if screenshots is not None:
            await page.screenshot(
                path=screenshots / "step-selected-desktop.png", animations="disabled"
            )

        second_step = activity.get_by_role("button", name="Step 2 Type text", exact=True)
        await second_step.click()
        await expect(first_step).to_have_attribute("aria-pressed", "false")
        await expect(second_step).to_have_attribute("aria-pressed", "true")
        second_shot = screen.get_by_role("img", name="Step 2 screenshot")
        await expect(second_shot).not_to_have_attribute("src", first_src)
        await expect(screen.locator(".marker")).to_have_count(0)
        second_src = await second_shot.get_attribute("src")
        assert second_src is not None
        await screen.get_by_role("button", name="Expand", exact=True).click()
        preview = page.get_by_role("dialog", name="Step 2 screenshot")
        await expect(preview).to_be_visible()
        await expect(preview.get_by_role("img")).to_have_attribute("src", second_src)
        await page.keyboard.press("Escape")

    await back.click()
    await expect(back).to_be_disabled()
    if not stop:
        await expect(screen.locator("#step-position")).to_have_text("Step 11 / 11")
        await expect(second_step).to_have_attribute("aria-pressed", "false")
        for locator in (
            screen.get_by_role("img", name="Device screenshot"),
            screen.locator("#step-position"),
            page.locator("#steps li").first,
        ):
            await expect(locator).to_be_in_viewport(ratio=1)
        assert await page.evaluate("document.documentElement.scrollHeight <= window.innerHeight"), (
            "The desktop panels should scroll internally"
        )
        if screenshots is not None:
            await page.screenshot(path=screenshots / "demo-cart-result.png", animations="disabled")
        await first_step.click()
        await demo.click()
        await expect(back).to_be_disabled()
        await expect(second_step).to_have_count(0)
        await stop_button.click()
        await expect(status).to_have_text("Stopped")
    await expect(demo).to_be_enabled()
    await expect(run).to_be_enabled()
    await expect(stop_button).to_be_hidden()


async def check_marker_centers(page: Page, points: tuple[tuple[int, int], ...]) -> None:
    markers = page.locator("#screen .marker")
    await expect(markers).to_have_count(len(points))
    image = await page.locator("#screen img").bounding_box()
    assert image is not None
    for index, (x, y) in enumerate(points):
        bounds = await markers.nth(index).bounding_box()
        assert bounds is not None
        expected_x = image["x"] + (x + 0.5) * image["width"] / 320
        expected_y = image["y"] + (y + 0.5) * image["height"] / 640
        assert abs(bounds["x"] + bounds["width"] / 2 - expected_x) < 0.5
        assert abs(bounds["y"] + bounds["height"] / 2 - expected_y) < 0.5


async def resize_frame(page: Page, *, width: int, height: int) -> None:
    image = await page.locator("#screen img").bounding_box()
    assert image is not None
    await page.set_viewport_size({"width": width, "height": height})
    await page.wait_for_function(
        'width => document.querySelector("#screen img").getBoundingClientRect().width !== width',
        arg=image["width"],
    )


async def check_live_view(page: Page, advance: asyncio.Event, screenshots: Path | None) -> None:
    screen = page.get_by_role("region", name="Device screen")
    activity = page.get_by_role("region", name="Run activity")
    back = screen.get_by_role("button", name="Back to live")
    position = screen.locator("#step-position")
    await expect(page.get_by_text("Tapped (120, 195)", exact=True)).to_be_visible()
    await expect(back).to_be_disabled()
    await expect(position).to_have_text("Step 1 / 1")
    await expect(page.locator("#status-count")).to_have_text("· 1 step")
    first = activity.get_by_role("button", name="Step 1 Tap", exact=True)
    await first.click()
    first_shot = screen.get_by_role("img", name="Step 1 screenshot", exact=True)
    await expect(first_shot).to_have_js_property("naturalWidth", 320)
    await expect(back).to_be_enabled()

    coordinates = screen.get_by_role("combobox", name="Coordinates")
    inspect = screen.get_by_role("button", name="Show coordinates")
    readout = screen.locator("#coordinate-readout")
    resolution = screen.locator("#screen-size")
    await expect(readout).to_be_hidden()
    await expect(resolution).to_have_text("320×640")
    await inspect.press("Enter")
    await expect(inspect).to_have_attribute("aria-pressed", "true")
    await expect(readout).to_have_text("Tap 120, 195")
    await coordinates.select_option("device")
    await expect(resolution).to_have_text("640×1280")
    await expect(readout).to_have_text("Tap 241, 391")

    viewport = page.viewport_size
    assert viewport is not None
    await check_marker_centers(page, ((120, 195),))
    await resize_frame(page, width=viewport["width"] - 30, height=viewport["height"] - 90)
    await check_marker_centers(page, ((120, 195),))

    advance.set()
    await expect(activity.get_by_text("Swiped across the screen", exact=True)).to_be_visible()
    await expect(first_shot).to_be_visible()
    await expect(first).to_have_attribute("aria-pressed", "true")
    await expect(position).to_have_text("Step 1 / 2")
    await expect(page.locator("#status-count")).to_have_text("· 2 steps")
    await expect(readout).to_have_text("Tap 241, 391")
    next_step = screen.get_by_role("button", name="Next")
    prev_step = screen.get_by_role("button", name="Prev")
    await expect(prev_step).to_be_disabled()
    await next_step.click()
    await expect(screen.get_by_role("img", name="Step 2 screenshot")).to_be_visible()
    await expect(position).to_have_text("Step 2 / 2")
    await expect(next_step).to_be_disabled()
    await expect(readout).to_have_text("Start 1, 1 · End 639, 1279")
    await check_marker_centers(page, ((0, 0), (319, 639)))
    await resize_frame(page, width=viewport["width"], height=viewport["height"])
    await check_marker_centers(page, ((0, 0), (319, 639)))
    await coordinates.select_option("model")
    await expect(readout).to_have_text("Start 0, 0 · End 319, 639")
    await screen.evaluate("(panel) => panel.scrollIntoView({block: 'start'})")
    await expect(coordinates).to_be_in_viewport(ratio=1)
    await expect(readout).to_be_in_viewport(ratio=1)
    await expect(back).to_be_in_viewport(ratio=1)
    if screenshots is not None:
        await page.screenshot(path=screenshots / "swipe-coordinates.png")

    await prev_step.click()
    await expect(first_shot).to_be_visible()
    await inspect.click()
    await expect(readout).to_be_hidden()
    await back.click()
    await expect(back).to_be_disabled()
    await expect(first).to_have_attribute("aria-pressed", "false")
    await expect(position).to_have_text("Step 2 / 2")
    await expect(screen.get_by_role("img", name="Device screenshot")).to_have_js_property(
        "naturalWidth", 300
    )
    await expect(page.locator("#screen .marker")).to_have_count(0)


async def check_panel(
    page: Page,
    origin: str,
    token: str,
    advance: asyncio.Event,
    finish: asyncio.Event,
    *,
    stop: bool,
    screenshots: Path | None,
) -> None:
    page_errors: list[str] = []
    page.on("pageerror", lambda error: page_errors.append(error.message))
    await page.goto(f"{origin}/?token={token}")
    await expect(page).to_have_url(f"{origin}/")
    await check_demo(page, stop=stop, screenshots=screenshots)

    settings_tab = page.get_by_role("tab", name="Settings")
    credentials_tab = page.get_by_role("tab", name="Credentials")
    await settings_tab.press("ArrowRight")
    await expect(credentials_tab).to_be_focused()
    await expect(credentials_tab).to_have_css("outline-style", "solid")
    await expect(credentials_tab).to_have_css("outline-width", "2px")
    await expect(page.get_by_role("tabpanel", name="Credentials")).to_be_visible()
    if screenshots is not None:
        await page.screenshot(path=screenshots / "keyboard-focus.png")
    await credentials_tab.press("ArrowLeft")
    await expect(page.get_by_role("tabpanel", name="Settings")).to_be_visible()
    steps_tab = page.get_by_role("tab", name="Steps")
    log_tab = page.get_by_role("tab", name="Log")
    await steps_tab.press("ArrowRight")
    await expect(page.get_by_role("tabpanel", name="Log")).to_be_visible()
    await log_tab.press("ArrowLeft")
    await expect(page.get_by_role("tabpanel", name="Steps")).to_be_visible()

    skill = page.get_by_label("Skill", exact=True)
    await expect(skill).to_be_visible()
    goal = page.get_by_role("textbox", name="Goal", exact=True)
    apply = page.get_by_role("button", name="Apply", exact=True)
    await expect(apply).to_be_disabled()
    original_goal = await goal.input_value()
    await goal.fill(original_goal + " Edited")
    await expect(apply).to_be_enabled()
    await goal.fill(original_goal)
    await expect(apply).to_be_disabled()
    await expect(goal).to_have_css("resize", "none")
    await skill.select_option("custom")
    await expect(goal).to_have_attribute("placeholder", "Example: Open the Profile screen.")
    await expect(goal).to_have_accessible_description("Leave blank to sign in.")
    await skill.select_option("search")
    await expect(goal).to_have_accessible_description(
        "Enter the search query and any result you expect."
    )
    await expect(goal).to_have_attribute("placeholder", "")
    device = page.get_by_role("combobox", name="Device", exact=True)
    package = page.get_by_role("combobox", name="Target app", exact=True)
    model = page.get_by_role("combobox", name="Model", exact=True)
    model_id = page.get_by_role("textbox", name="Claude model ID", exact=True)
    await model.select_option(label="Claude Sonnet 5.5 (default)")
    await expect(model_id).to_be_hidden()
    await model.press("ArrowDown")
    await expect(model).to_have_value("claude-haiku-5-5")
    await model.select_option(label="Enter a model ID…")
    await model_id.fill("my-other-claude-model")
    save = page.get_by_role("button", name="Save to .env")
    await expect(save).to_be_hidden()
    await page.get_by_text("Settings file", exact=True).press("Enter")
    await save.click()
    await expect(page.locator("#settings-msg")).to_have_text("Saved to .env")
    await expect(model_id).to_have_value("my-other-claude-model")
    await expect(apply).to_be_disabled()
    await page.reload()
    await expect(model_id).to_have_value("my-other-claude-model")
    await model.select_option(label="Claude Sonnet 5.5 (default)")
    await expect(model_id).to_be_hidden()

    await page.get_by_text("Advanced settings", exact=True).click()
    adb = page.get_by_role("combobox", name="ADB executable", exact=True)
    await expect(adb).to_have_value("adb")
    await adb.select_option(label="Use a custom path…")
    await expect(page.get_by_role("textbox", name="ADB executable path")).to_be_focused()
    await adb.select_option(label="Find adb on PATH (default)")
    await page.get_by_text("Advanced settings", exact=True).click()

    await expect(page.get_by_role("option", name="playwright-device")).to_have_count(1)
    await device.select_option("")
    await expect(page.locator("#package-status")).to_have_text(
        "Select a ready device to see its apps."
    )
    await package.select_option("")
    await skill.select_option("login")
    await expect(package).to_have_attribute("required")
    credential_hint = page.get_by_text("Choose which app may receive saved credentials.")
    await expect(credential_hint).to_be_visible()
    await page.get_by_role("button", name="Run", exact=True).click()
    await expect(package).to_be_focused()

    await device.select_option("playwright-device")
    await package.select_option("com.android.settings")
    await device.select_option("other-device")
    await expect(package.locator("option", has_text="com.example.other")).to_have_count(1)
    await expect(package.locator("option", has_text="com.example.shop")).to_have_count(0)
    await expect(package).to_have_value("com.android.settings")
    await page.get_by_role("button", name="Refresh devices").click()
    await expect(package.locator("option", has_text="com.example.other")).to_have_count(1)
    await package.select_option(label="Enter a package ID…")
    await expect(page.get_by_role("textbox", name="Android package ID")).to_be_focused()
    await page.get_by_role("button", name="Run", exact=True).click()
    await expect(page.get_by_role("textbox", name="Android package ID")).to_be_focused()
    await page.get_by_role("textbox", name="Android package ID").fill("com.example.manual")
    await apply.click()
    await expect(page.locator("#settings-msg")).to_have_text("Applied")
    await expect(apply).to_be_disabled()
    await expect(package).to_have_value("com.example.manual")
    await package.select_option("com.example.other")
    if screenshots is not None:
        await page.evaluate("window.scrollTo(0, 0)")
        name = "choices-narrow.png" if stop else "choices-desktop.png"
        await page.screenshot(path=screenshots / name)
    await skill.select_option("search")
    await expect(package).not_to_have_attribute("required")
    await goal.fill("Search for blue shoes")
    await expect(apply).to_be_enabled()

    run = page.get_by_role("button", name="Run", exact=True)
    await run.press("Enter")
    status = page.locator("#status-label")
    await expect(status).to_have_text("Running")
    if not stop:
        await expect(page.get_by_role("button", name="Stop", exact=True)).to_be_focused()
    await expect(page.locator("#demo-context")).to_be_hidden()
    await check_live_view(page, advance, screenshots)

    if stop:
        await page.get_by_role("button", name="Stop", exact=True).click()
    else:
        finish.set()
    await expect(status).to_have_text("Stopped" if stop else "Success")
    await expect(apply).to_be_disabled()
    assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
        "The panel overflows the viewport horizontally"
    )
    assert not page_errors, f"Uncaught browser errors: {page_errors}"


async def smoke(
    listener: socket.socket, env_file: Path, channel: str | None, screenshots: Path | None
) -> None:
    advance = asyncio.Event()
    finish = asyncio.Event()
    state = make_state(env_file, advance, finish)
    port = listener.getsockname()[1]
    origin = f"http://{HOST}:{port}"
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(state, port),
            access_log=False,
            log_level="warning",
            timeout_graceful_shutdown=2,
        )
    )

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel=channel)
        server_task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            for width, height, scheme in (
                (1440, 900, "dark"), (1280, 720, "light"), (390, 844, "light")
            ):
                advance.clear()
                finish.clear()
                case_screenshots = None
                if screenshots is not None:
                    case_screenshots = screenshots / f"{width}x{height}-{scheme}"
                    case_screenshots.mkdir(parents=True, exist_ok=True)
                context = await browser.new_context(
                    viewport={"width": width, "height": height}, color_scheme=scheme
                )
                try:
                    page = await context.new_page()
                    page.set_default_timeout(8_000)
                    await check_panel(
                        page, origin, state.token, advance, finish, stop=width == 390,
                        screenshots=case_screenshots,
                    )
                    contents = await asyncio.to_thread(env_file.read_text, encoding="utf-8")
                    assert "my-other-claude-model" in contents
                    if case_screenshots is not None:
                        await page.screenshot(path=case_screenshots / "panel.png")
                    print(f"PASS {width}x{height} {scheme}", flush=True)
                finally:
                    await context.close()
        finally:
            server.should_exit = True
            await browser.close()
            await server_task


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", choices=("chrome", "msedge"), help="Use an installed browser.")
    parser.add_argument("--screenshots", type=Path, help="Save desktop and narrow viewport PNGs.")
    args = parser.parse_args()
    if args.screenshots is not None:
        args.screenshots.mkdir(parents=True, exist_ok=True)

    for name in (*FIELD_BY_NAME, *PANEL_SECRETS):
        os.environ.pop(name, None)
    with (
        TemporaryDirectory(prefix="appiumbot-panel-") as directory,
        socket.create_server((HOST, 0)) as listener,
    ):
        asyncio.run(smoke(listener, Path(directory) / ".env", args.channel, args.screenshots))


if __name__ == "__main__":
    main()
