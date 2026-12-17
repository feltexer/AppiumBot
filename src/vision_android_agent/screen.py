"""Screenshots prepared for Claude, and the model's coordinates mapped back to the device."""

from __future__ import annotations

import base64
import io
import math
from dataclasses import dataclass

from PIL import Image

# Claude vision limits: 3.75 MP per image and about 5 MB in base64 (we keep a margin).
MAX_IMAGE_PIXELS = 3_750_000
MAX_IMAGE_BYTES = 3_500_000


@dataclass(frozen=True)
class ScreenFrame:
    """A screenshot ready for Claude, plus what is needed to map coordinates back."""

    base64_data: str
    media_type: str
    width: int  # size of the image the model sees
    height: int
    device_width: int  # real size of the device screen
    device_height: int

    def to_device(self, x: int, y: int) -> tuple[int, int]:
        """Convert coordinates in the image the model saw into device pixels."""
        if not (0 <= x < self.width and 0 <= y < self.height):
            raise ValueError(
                f"coordinates ({x}, {y}) are outside the {self.width}x{self.height} screenshot"
            )
        # Each image pixel covers a block of device pixels: tap the centre of that block, so the
        # edges of the screenshot reach the edges of the screen.
        dx = min(int((x + 0.5) * self.device_width / self.width), self.device_width - 1)
        dy = min(int((y + 0.5) * self.device_height / self.height), self.device_height - 1)
        return dx, dy


def encode_frame(png: bytes, max_edge: int) -> ScreenFrame:
    """Downscale a PNG screenshot to sizes the API accepts as they are, and encode it.

    We downscale ourselves: if the API had to shrink the image, the model's coordinates would
    no longer match ours and every tap would land in the wrong place.
    """
    with Image.open(io.BytesIO(png)) as original:
        original.load()
        device_w, device_h = original.size
        scale = min(
            1.0,
            max_edge / max(device_w, device_h),
            math.sqrt(MAX_IMAGE_PIXELS / (device_w * device_h)),
        )
        image: Image.Image = original
        if scale < 1.0:
            size = (max(1, int(device_w * scale)), max(1, int(device_h * scale)))
            image = original.resize(size, Image.Resampling.LANCZOS)
        width, height = image.size

        buffer = io.BytesIO()
        image.save(buffer, format="PNG")  # lossless: small text stays readable
        media_type = "image/png"
        if buffer.tell() > MAX_IMAGE_BYTES:
            buffer = io.BytesIO()
            image.convert("RGB").save(buffer, format="JPEG", quality=85)
            media_type = "image/jpeg"

    return ScreenFrame(
        base64_data=base64.standard_b64encode(buffer.getvalue()).decode("ascii"),
        media_type=media_type,
        width=width,
        height=height,
        device_width=device_w,
        device_height=device_h,
    )
