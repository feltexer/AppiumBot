from __future__ import annotations

import base64
import os

import pytest
from PIL import Image

from tests.helpers import blank_png, png_bytes
from vision_android_agent.screen import ScreenFrame, encode_frame


def test_a_phone_screenshot_is_downscaled_to_the_long_edge() -> None:
    frame = encode_frame(blank_png(1080, 2400), max_edge=1568)

    assert (frame.width, frame.height) == (705, 1568)
    assert (frame.device_width, frame.device_height) == (1080, 2400)
    assert frame.media_type == "image/png"


def test_a_small_screenshot_keeps_its_size() -> None:
    frame = encode_frame(blank_png(400, 800), max_edge=1568)

    assert (frame.width, frame.height) == (400, 800)


def test_the_encoded_image_is_base64_png() -> None:
    frame = encode_frame(blank_png(400, 800), max_edge=1568)

    assert base64.standard_b64decode(frame.base64_data).startswith(b"\x89PNG")


def test_a_noisy_screenshot_falls_back_to_jpeg() -> None:
    # Random pixels do not compress, so the PNG would exceed the size limit.
    side = 1900
    noise = Image.frombytes("RGB", (side, side), os.urandom(side * side * 3))

    frame = encode_frame(png_bytes(noise), max_edge=2576)

    assert frame.media_type == "image/jpeg"


def test_coordinates_map_back_to_device_pixels() -> None:
    frame = encode_frame(blank_png(1080, 2400), max_edge=1568)

    assert frame.to_device(353, 784) == (541, 1200)
    assert frame.to_device(0, 0) == (0, 0)
    assert frame.to_device(704, 1567) == (1079, 2399)


@pytest.mark.parametrize(("x", "y"), [(-1, 10), (10, -1), (705, 10), (10, 1568)])
def test_coordinates_outside_the_screenshot_are_rejected(x: int, y: int) -> None:
    frame = ScreenFrame("", "image/png", 705, 1568, 1080, 2400)

    with pytest.raises(ValueError, match="outside"):
        frame.to_device(x, y)
