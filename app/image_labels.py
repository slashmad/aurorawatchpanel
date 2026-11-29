"""White UTC timestamp label in the lower-left corner of solar images."""
from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",
    "DejaVuSans-Bold.ttf",
)


@lru_cache(maxsize=16)
def _font(size: int):
    for name in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def label_text(instrument: str, when: datetime) -> str:
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return f"{instrument}  {when.astimezone(timezone.utc):%Y-%m-%d %H:%M:%S} UTC"


def draw_label(img: Image.Image, text: str, *, backdrop: bool = False) -> Image.Image:
    """Draw `text` in white at the lower-left corner, scaled to the image width.

    The corners of a full-disk solar image lie outside the disk, so the label
    never covers solar data. `backdrop` adds a dark box for busy backgrounds.
    """
    w, h = img.size
    size = max(10, round(w * 0.022))
    margin = max(4, round(w * 0.012))
    draw = ImageDraw.Draw(img)
    font = _font(size)
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    x = margin - left
    y = h - margin - bottom
    if backdrop:
        pad = max(2, size // 4)
        draw.rectangle((x + left - pad, y + top - pad, x + right + pad, y + bottom + pad), fill=(0, 0, 0))
    stroke = max(1, size // 14)
    draw.text((x, y), text, font=font, fill=(255, 255, 255), stroke_width=stroke, stroke_fill=(0, 0, 0))
    return img
