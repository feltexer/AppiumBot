"""Replay a bundled recording of scripted actions on an Android emulator."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from importlib.resources import files
from typing import NotRequired, TypedDict

from vision_android_agent.orchestrator import ActionEvent, EventSink, ResultEvent, ScreenEvent
from vision_android_agent.runner import EXIT_SUCCESS, RunReport
from vision_android_agent.screen import ScreenFrame, encode_frame

log = logging.getLogger(__name__)


class RecordedStep(TypedDict):
    action: str
    points: list[tuple[int, int]]
    note: str
    result: NotRequired[str]


class Recording(TypedDict):
    device: tuple[int, int]
    seconds: float
    steps: list[RecordedStep]


def _read_recording() -> tuple[Recording, list[ScreenFrame]]:
    assets = files("vision_android_agent").joinpath("panel_assets")
    recording: Recording = json.loads(assets.joinpath("demo.json").read_text(encoding="utf-8"))
    device_width, device_height = recording["device"]
    frames = [
        replace(
            encode_frame(assets.joinpath(f"demo-{step}.png").read_bytes(), 960),
            device_width=device_width,
            device_height=device_height,
        )
        for step in range(1, len(recording["steps"]) + 1)
    ]
    return recording, frames


async def replay_demo(sink: EventSink) -> RunReport:
    recording, frames = await asyncio.to_thread(_read_recording)
    steps = recording["steps"]
    for number, (step, frame) in enumerate(zip(steps, frames, strict=True), start=1):
        sink(ScreenEvent(frame))
        await asyncio.sleep(1.0)
        log.info("Demo step %d/%d: %s", number, len(steps), step["action"])
        sink(
            ActionEvent(
                number,
                len(steps),
                step["action"],
                tuple((x, y) for x, y in step["points"]),
                step["note"],
            )
        )
        if "result" in step:
            sink(ResultEvent(number, step["result"], False))
            await asyncio.sleep(1.25)
    return RunReport(
        EXIT_SUCCESS, f"Scripted emulator run completed in {len(steps)} steps "
        f"({recording['seconds']} s on Android 16)."
    )
