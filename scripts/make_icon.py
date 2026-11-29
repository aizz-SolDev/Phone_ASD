"""Generate ``assets/soldev-mirror.ico`` (window + taskbar icon).

Reproducible on purpose: run this instead of committing a mystery binary.

Usage::

    python scripts\\make_icon.py
"""

from __future__ import annotations

import io
import struct
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)

BG = (11, 15, 23, 255)
ACCENT = (0, 122, 255, 255)
ACCENT_LIGHT = (122, 192, 255, 255)
SCREEN_TINT = (0, 122, 255, 52)
TEXT = (232, 238, 248, 255)


def render(size: int) -> Image.Image:
    """Dark rounded tile + phone outline + cast arcs, drawn at 8x then downscaled."""
    scale = 8
    side = size * scale
    image = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    # dark rounded tile
    draw.rounded_rectangle(
        (0, 0, side - 1, side - 1), radius=int(side * 0.22), fill=BG
    )

    # phone: outline + faint screen, placed left of centre so the arcs fit
    stroke = max(int(side * 0.052), scale)
    left, right = side * 0.20, side * 0.52
    top, bottom = side * 0.15, side * 0.85
    draw.rounded_rectangle(
        (left, top, right, bottom),
        radius=int(side * 0.10),
        fill=(0, 122, 255, 26),
        outline=ACCENT_LIGHT,
        width=stroke,
    )

    # home indicator
    bar = (right - left) * 0.32
    bar_y = bottom - (bottom - top) * 0.115
    draw.rounded_rectangle(
        (
            (left + right) / 2 - bar / 2,
            bar_y,
            (left + right) / 2 + bar / 2,
            bar_y + stroke * 0.8,
        ),
        radius=stroke,
        fill=TEXT,
    )

    # cast arcs radiating from the phone's right edge
    origin = (right - stroke * 0.4, top + (bottom - top) * 0.46)
    arc_width = max(int(side * 0.045), scale)
    for ratio in (0.155, 0.245):
        draw.arc(
            (
                origin[0] - side * ratio,
                origin[1] - side * ratio,
                origin[0] + side * ratio,
                origin[1] + side * ratio,
            ),
            start=-58,
            end=58,
            fill=ACCENT,
            width=arc_width,
        )
    dot = max(stroke * 1.2, side * 0.035)
    draw.ellipse(
        (origin[0] - dot, origin[1] - dot, origin[0] + dot, origin[1] + dot),
        fill=ACCENT_LIGHT,
    )

    return image.resize((size, size), Image.LANCZOS)


def write_ico(path: Path, images: list[Image.Image]) -> None:
    """Write a PNG-compressed ICO: one entry per size so every size stays crisp.

    Pillow's own ICO writer rescales a single image, which blurs small sizes.
    """
    payloads = []
    for image in images:
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        payloads.append(buffer.getvalue())

    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = b""
    for image, payload in zip(images, payloads):
        dimension = 0 if image.width >= 256 else image.width
        entries += struct.pack(
            "<BBBBHHII", dimension, dimension, 0, 0, 1, 32, len(payload), offset
        )
        offset += len(payload)
    path.write_bytes(header + entries + b"".join(payloads))


def main() -> int:
    ASSETS.mkdir(exist_ok=True)
    images = [render(size) for size in SIZES]
    ico = ASSETS / "soldev-mirror.ico"
    write_ico(ico, images)
    images[-1].save(ASSETS / "soldev-mirror.png")
    print(f"dibuat: {ico} ({ico.stat().st_size / 1024:.1f} KB, {len(SIZES)} ukuran)")
    print(f"dibuat: {ASSETS / 'soldev-mirror.png'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
