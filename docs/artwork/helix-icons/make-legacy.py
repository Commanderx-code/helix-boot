#!/usr/bin/env python3
"""Draw the masters for the Legacy PCs category: an old computer, and its tools' icons.

    docs/artwork/helix-icons/make-legacy.py

The 32-bit builds of tools already on the stick keep their own icon, with a 32 on it. antiX,
FreeDOS and Tiny Core get a drawing of what they are, not their projects' logos.
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
N, SS = 128, 8
FONTS = [Path(d) / "DejaVuSans-Bold.ttf" for d in ("/usr/share/fonts/TTF", "/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu")]


def font(size: float) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(next(f for f in FONTS if f.is_file())), round(size * SS))


def shaded(shape, top, bottom, outline=(38, 38, 44), width=2.5) -> Image.Image:
    """`shape(draw, fill, outline, width)` filled with a vertical gradient, and outlined."""
    size = (N * SS, N * SS)
    mask = Image.new("L", size)
    shape(ImageDraw.Draw(mask), 255, None, 0)
    y0, y1 = mask.getbbox()[1], mask.getbbox()[3]
    ramp = Image.new("RGB", (1, N * SS))
    for y in range(N * SS):
        k = min(1, max(0, (y - y0) / (y1 - y0)))
        ramp.putpixel((0, y), tuple(round(a + (b - a) * k) for a, b in zip(top, bottom)))
    out = Image.new("RGBA", size)
    out.paste(ramp.resize(size), (0, 0), mask)
    shape(ImageDraw.Draw(out), None, (*outline, 255), round(width * SS))
    return out


def box(x0, y0, x1, y1, r):
    return lambda d, fill, line, w: d.rounded_rectangle([v * SS for v in (x0, y0, x1, y1)], r * SS, fill, line, w)


def oval(x0, y0, x1, y1):
    return lambda d, fill, line, w: d.ellipse([v * SS for v in (x0, y0, x1, y1)], fill, line, w)


def canvas() -> Image.Image:
    return Image.new("RGBA", (N * SS, N * SS))


def lay(im: Image.Image, *args, **kw) -> None:
    im.alpha_composite(shaded(*args, **kw))


def rect(im, x0, y0, x1, y1, fill) -> None:
    ImageDraw.Draw(im).rectangle([v * SS for v in (x0, y0, x1, y1)], fill)


def gloss(im: Image.Image, shape, strength=95) -> None:
    """A soft highlight over the top of `shape`."""
    mask = Image.new("L", im.size)
    shape(ImageDraw.Draw(mask), strength, None, 0)
    fade = Image.linear_gradient("L").resize(im.size).point(lambda v: 255 - v)
    white = Image.new("RGBA", im.size, (255, 255, 255, 0))
    white.putalpha(Image.composite(fade.point(lambda v: v * strength // 255), Image.new("L", im.size), mask))
    im.alpha_composite(white)


def text(im, x, y, words, size, fill, edge=None) -> None:
    ImageDraw.Draw(im).text((x * SS, y * SS), words, fill, font(size), "mm",
                            stroke_width=round(size * SS / 9) if edge else 0, stroke_fill=edge)


def save(im: Image.Image, name: str) -> None:
    im.resize((N, N), Image.Resampling.LANCZOS).save(HERE / f"{name}.png", optimize=True)


def computer() -> Image.Image:
    """A beige PC: a tube monitor with a green prompt, on a desktop case with a floppy drive."""
    im = canvas()
    lay(im, box(5, 86, 123, 122, 6), (238, 228, 200), (176, 163, 128))
    rect(im, 70, 97, 114, 101, (52, 48, 40, 255))
    rect(im, 86, 101, 99, 104, (120, 110, 88, 255))
    for x in range(14, 50, 6):
        rect(im, x, 96, x + 3, 112, (140, 128, 100, 255))
    lay(im, oval(104, 107, 113, 116), (150, 255, 170), (20, 190, 80), width=1.5)
    lay(im, box(16, 5, 112, 86, 10), (250, 242, 218), (190, 177, 142))
    lay(im, box(26, 14, 102, 74, 8), (6, 40, 26), (12, 84, 52), outline=(70, 64, 50))
    text(im, 60, 44, "C:\\>", 26, (110, 255, 160, 255))
    gloss(im, box(29, 17, 99, 40, 6), 80)
    return im


def floppy(label: str) -> Image.Image:
    im = canvas()
    lay(im, box(8, 8, 120, 120, 9), (74, 140, 255), (14, 52, 158))
    lay(im, box(34, 9, 94, 46, 3), (246, 248, 252), (150, 158, 172), width=2)
    rect(im, 72, 15, 84, 40, (28, 60, 140, 255))
    lay(im, box(20, 58, 108, 119, 4), (255, 255, 255), (212, 218, 230), width=2)
    rect(im, 22, 60, 106, 67, (255, 120, 30, 255))
    text(im, 64, 93, label, 33, (16, 30, 70, 255))
    gloss(im, box(11, 11, 117, 60, 7), 70)
    return im


def ant() -> Image.Image:
    im = canvas()
    legs = canvas()
    d = ImageDraw.Draw(legs)
    for y, dy in ((56, -20), (64, 2), (72, 26)):
        for s in (-1, 1):
            d.line([v * SS for v in (64, y, 64 + s * 30, y + dy * .45, 64 + s * 52, y + dy + 8)],
                   (96, 14, 14, 255), 7 * SS, "curve")
    for s in (-1, 1):
        d.line([v * SS for v in (64 + s * 7, 24, 64 + s * 18, 10, 64 + s * 32, 6)], (96, 14, 14, 255), 5 * SS, "curve")
    im.alpha_composite(legs)
    for shape in (oval(38, 74, 90, 125), oval(48, 45, 80, 80), oval(42, 15, 86, 53)):
        lay(im, shape, (255, 104, 84), (168, 16, 20), outline=(74, 8, 10))
        gloss(im, shape, 110)
    for x in (54, 74):
        lay(im, oval(x - 6, 27, x + 6, 41), (255, 255, 255), (220, 226, 236), width=1)
        ImageDraw.Draw(im).ellipse([v * SS for v in (x - 2.5, 32, x + 3, 38)], (20, 20, 24, 255))
    return im


def chip() -> Image.Image:
    """A small processor: Tiny Core is a whole desktop in a few megabytes."""
    im = canvas()
    for i in range(5):
        p = 32 + i * 14
        for pin in ((p, 4, p + 8, 124), (4, p, 124, p + 8)):
            lay(im, box(*pin, 2), (255, 226, 130), (196, 146, 40), outline=(92, 66, 14), width=1.5)
    lay(im, box(18, 18, 110, 110, 10), (66, 206, 132), (8, 96, 62))
    lay(im, box(33, 33, 95, 95, 6), (234, 240, 246), (136, 146, 160), width=2)
    text(im, 64, 65, "TC", 35, (10, 84, 54, 255))
    gloss(im, box(21, 21, 107, 60, 8), 70)
    return im


def thirty_two(name: str) -> Image.Image:
    """A tool's own icon with a 32 in the corner, readable at the menu's 40 pixels."""
    with Image.open(HERE / f"{name}.png") as own:
        im = own.convert("RGBA").resize((N * SS, N * SS), Image.Resampling.LANCZOS)
    tag = box(58, 72, 126, 126, 11)
    shade = Image.new("L", im.size)
    tag(ImageDraw.Draw(shade), 170, None, 0)
    dark = Image.new("RGBA", im.size, (0, 0, 0, 0))
    dark.putalpha(shade.filter(ImageFilter.GaussianBlur(4 * SS)))
    im.alpha_composite(dark)
    lay(im, tag, (255, 170, 60), (214, 84, 0), outline=(255, 244, 226), width=4)
    text(im, 92, 99.5, "32", 42, (255, 255, 255, 255), (110, 40, 0, 255))
    return im


def main() -> None:
    save(computer(), "cat-legacy")
    save(ant(), "antix")
    save(floppy("DOS"), "freedos")
    save(chip(), "tinycore")
    for name in ("gparted", "memtest86plus", "systemrescue"):
        save(thirty_two(name), f"{name}-32bit")


if __name__ == "__main__":
    main()
