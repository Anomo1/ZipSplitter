"""Draws the icon: one block, cut in two by a zipper that runs like a Z.

Run `python tools/make_icon.py` after changing it. Writes the pictures in zipsplitter/.
"""

import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
INK, MINT, TAPE = "#12352d", "#a6d8c5", "#ff6fa8"


def draw(size: int) -> Image.Image:
    scale = 16 if size <= 64 else 4
    s = size * scale
    small = size < 40
    width = 0.18 if small else 0.16
    top, bottom, left, right = 0.3, 0.7, 0.28, 0.72

    def at(*points: tuple[float, float]) -> list[tuple[float, float]]:
        return [(x * s, y * s) for x, y in points]

    # Two halves that fill the block on either side of the seam.
    block = Image.new("RGB", (s, s), MINT)
    pen = ImageDraw.Draw(block)
    pen.polygon(at((0, 0), (1, 0), (1, bottom), (left, bottom), (right, top), (0, top)), fill=INK)

    seam = at((-0.2, top), (right, top), (left, bottom), (1.2, bottom))
    pen.line(seam, fill=TAPE, width=round(width * s))
    half = width / 2
    for x, y in seam[1:3]:
        pen.ellipse((x - half * s, y - half * s, x + half * s, y + half * s), fill=TAPE)

    # Teeth reach into the seam from both halves in turn. Too fine for the small sizes.
    if not small:
        pitch, tooth, reach = 0.132, 0.05, 0.075
        for n in range(4):
            for y, x in ((top, 0.055 + n * pitch), (bottom, 0.945 - n * pitch)):
                pen.rectangle(at((x - tooth / 2, y - half - 0.01), (x + tooth / 2, y - half + reach)), fill=INK)
                x += pitch / 2 if y == top else -pitch / 2
                pen.rectangle(at((x - tooth / 2, y + half - reach), (x + tooth / 2, y + half + 0.01)), fill=MINT)

    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, s - 1, s - 1), radius=0.2 * s, fill=255)
    block.putalpha(mask)
    return block.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    sys.path.insert(0, str(ROOT))
    from zipsplitter.app import ICON_SIZES

    target = ROOT / "zipsplitter"
    draw(256).save(target / "icon.png", optimize=True)

    sheet = Image.new("RGBA", (sum(ICON_SIZES), max(ICON_SIZES)))
    x = 0
    for size in ICON_SIZES:
        sheet.paste(draw(size), (x, 0))
        x += size
    sheet.save(target / "icon-sizes.png", optimize=True)

    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    images = [draw(size) for size in sizes]
    images[-1].save(target / "icon.ico", sizes=[(n, n) for n in sizes], append_images=images[:-1])


if __name__ == "__main__":
    main()
