"""Posters for Plex' franchises, drawn here.

A textless poster as background, darkened from below, with the series' name in up to three lines, a red
line and a label (FILMREIHE). The measures come from a poster made by hand at 1000 × 1500 px: Hanken
Grotesk Bold at 125 pt with 133 pt from baseline to baseline, Light at 55 pt for the label. A long name
gets a smaller size until it fits; the name and the size can also be set by hand.
"""
from __future__ import annotations

import io
import itertools
import logging
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps, features

from .. import imaging

log = logging.getLogger("programarr.franchises")

FONTS = Path(__file__).resolve().parent.parent / "assets" / "fonts"
BOLD = FONTS / "HankenGrotesk-Bold.ttf"
LIGHT = FONTS / "HankenGrotesk-Light.ttf"

WIDTH, HEIGHT = 1000, 1500
LEFT = 93  # where the lines start; the ink of the first letter begins a few pixels further right
MAX_WIDTH = WIDTH - 2 * LEFT  # the same margin on the right
TITLE_SIZE = 125  # px; on a 1000 × 1500 canvas at 72 ppi a point is a pixel
MIN_SIZE = 50
MAX_LINES = 3
LEADING = 133 / 125  # baseline to baseline, relative to the size
TITLE_TRACKING = 0.0232  # em: 2.9 px at 125 px
LAST_BASELINE = 1157  # the name grows upwards from here
DIVIDER = (95, 1220, 302, 7)  # x, y, width, height
RED = (255, 5, 0)
LABEL_SIZE = 55
LABEL_TRACKING = 0.018  # em: 1 px at 55 px
LABEL_BASELINE = 1306
SHADE_ABOVE = 260  # the shade begins this far above the name
SHADE_MAX = 0.9  # its strength at the bottom edge
QUALITY = 92
VERSION = 1  # raise when the drawing changes: posters made with an older version are made again

DEFAULT_LABEL = "Collection"
_SUFFIXES = ("Collection", "Filmreihe")  # what TMDB appends to a series' name (English, German)
_SEPARATORS = " -–—:"


@dataclass
class Layout:
    lines: list[str]
    size: int
    fitted: bool  # the size was chosen here; False: set by hand
    overflow: bool  # a line runs past the right margin
    baselines: list[int]


# -- text -------------------------------------------------------------------------------------------

def default_title(name: str, label: str = "") -> str:
    """The series' name from Plex' collection title: without the label word Plex appends (Filmreihe,
    Collection) and without colons, as in «Mission Impossible»."""
    text = " ".join(str(name or "").split())
    for word in dict.fromkeys(word for word in (label, *_SUFFIXES) if word):
        if text.lower().endswith(" " + word.lower()):
            text = text[: -len(word)].rstrip(_SEPARATORS)
            break
    text = re.sub(r"\s*:\s*", " ", text)
    return " ".join(text.split()) or " ".join(str(name or "").split())


def detect_label(names: list[str]) -> str:
    """The word Plex appends to most franchise names (Filmreihe in German libraries), else Collection."""
    words = Counter(name.split()[-1] for name in names if len(name.split()) > 1)
    if words:
        word, count = words.most_common(1)[0]
        if count * 2 >= len(names) and word[:1].isalpha():
            return word
    return DEFAULT_LABEL


@lru_cache(maxsize=64)
def _font(path: str, size: int) -> ImageFont.FreeTypeFont:
    engine = ImageFont.Layout.RAQM if features.check_feature("raqm") else ImageFont.Layout.BASIC
    return ImageFont.truetype(path, size, layout_engine=engine)


def kerning_available() -> bool:
    """Kerning needs Pillow's Raqm layout (FriBiDi on the system)."""
    return bool(features.check_feature("raqm"))


def _positions(font: ImageFont.FreeTypeFont, text: str, tracking: float) -> list[float]:
    """Where each letter starts: the font's advances with kerning, plus the tracking."""
    return [font.getlength(text[: index + 1]) - font.getlength(char) + index * tracking
            for index, char in enumerate(text)]


def line_width(text: str, size: int) -> float:
    if not text:
        return 0.0
    font = _font(str(BOLD), size)
    return font.getlength(text) + (len(text) - 1) * size * TITLE_TRACKING


def _splits(words: list[str], count: int):
    for cuts in itertools.combinations(range(1, len(words)), count - 1):
        bounds = (0, *cuts, len(words))
        yield [" ".join(words[start:end]) for start, end in itertools.pairwise(bounds)]


def _best_split(words: list[str], size: int) -> tuple[list[str], bool]:
    """The fewest lines that fit, as even as possible; if nothing fits, the narrowest three lines."""
    if not words:
        return [""], True
    tightest: tuple[float, list[str]] | None = None
    for count in range(1, min(len(words), MAX_LINES) + 1):
        best: tuple[float, list[str]] | None = None
        for lines in _splits(words, count):
            widest = max(line_width(line, size) for line in lines)
            if widest <= MAX_WIDTH and (best is None or widest < best[0]):
                best = (widest, lines)
            if tightest is None or widest < tightest[0]:
                tightest = (widest, lines)
        if best is not None:
            return best[1], True
    return tightest[1], False  # type: ignore[index]


def _baselines(count: int, size: int) -> list[int]:
    leading = round(size * LEADING)
    return [LAST_BASELINE - (count - 1 - index) * leading for index in range(count)]


def layout(title: str, size: int | None = None) -> Layout:
    """Lines and size for a name. Line breaks typed by hand are kept (a fourth line joins the third);
    otherwise the words go into as few lines as fit. Without a size, the largest that fits up to 125."""
    typed = [" ".join(line.split()) for line in str(title or "").upper().splitlines()]
    typed = [line for line in typed if line]
    if len(typed) > MAX_LINES:
        typed = typed[: MAX_LINES - 1] + [" ".join(typed[MAX_LINES - 1:])]
    words = typed[0].split() if len(typed) == 1 else []
    sizes = [max(MIN_SIZE, min(int(size), TITLE_SIZE))] if size else range(TITLE_SIZE, MIN_SIZE - 1, -1)
    lines: list[str] = typed or [""]
    fits = False
    chosen = sizes[0]
    for chosen in sizes:
        if len(typed) > 1:
            lines, fits = typed, all(line_width(line, chosen) <= MAX_WIDTH for line in typed)
        else:
            lines, fits = _best_split(words, chosen)
        if fits:
            break
    return Layout(lines=lines, size=chosen, fitted=not size, overflow=not fits, baselines=_baselines(len(lines), chosen))


# -- drawing ----------------------------------------------------------------------------------------

def background(data: bytes) -> Image.Image:
    """The background filled into 1000 × 1500 (cropped in the middle if it is not 2:3)."""
    try:
        image = Image.open(io.BytesIO(data))
        image = ImageOps.exif_transpose(image)
    except (OSError, SyntaxError, ValueError) as exc:
        raise imaging.ImageError("Not a readable image") from exc
    if image.mode != "RGB":
        rgba = image.convert("RGBA")
        image = Image.new("RGB", rgba.size, (0, 0, 0))
        image.paste(rgba, mask=rgba.split()[-1])
    if image.width < imaging.MIN_SIDE or image.height < imaging.MIN_SIDE:
        raise imaging.ImageError(f"Image too small ({image.width} × {image.height} px)")
    return ImageOps.fit(image, (WIDTH, HEIGHT), Image.Resampling.LANCZOS, centering=(0.5, 0.5))


def _shade(image: Image.Image, start: int) -> Image.Image:
    """Darken from the bottom edge up to start, fading out upwards."""
    start = max(0, min(start, HEIGHT - 1))
    rows = np.arange(HEIGHT, dtype=np.float32)
    t = np.clip((rows - start) / max(1, HEIGHT - start), 0.0, 1.0)
    keep = 1.0 - SHADE_MAX * t * t * (3.0 - 2.0 * t)
    pixels = np.asarray(image, dtype=np.float32) * keep[:, None, None]
    return Image.fromarray(np.clip(pixels + 0.5, 0, 255).astype(np.uint8), "RGB")


def _draw(draw: ImageDraw.ImageDraw, x: float, baseline: float, text: str, font: ImageFont.FreeTypeFont,
          tracking: float) -> None:
    for char, offset in zip(text, _positions(font, text, tracking)):
        if not char.isspace():
            draw.text((x + offset, baseline), char, font=font, fill=(255, 255, 255), anchor="ls")


def render(base: Image.Image, title_layout: Layout, label: str, stamp: dict | None = None) -> bytes:
    """The poster as JPEG."""
    size = title_layout.size
    title_font = _font(str(BOLD), size)
    cap = -title_font.getbbox("H", anchor="ls")[1]
    image = _shade(base, title_layout.baselines[0] - cap - SHADE_ABOVE)
    draw = ImageDraw.Draw(image)
    for line, baseline in zip(title_layout.lines, title_layout.baselines):
        _draw(draw, LEFT, baseline, line, title_font, size * TITLE_TRACKING)
    x, y, width, height = DIVIDER
    draw.rectangle((x, y, x + width - 1, y + height - 1), fill=RED)
    label_text = " ".join(str(label or "").upper().split())
    if label_text:
        _draw(draw, LEFT, LABEL_BASELINE, label_text, _font(str(LIGHT), LABEL_SIZE), LABEL_SIZE * LABEL_TRACKING)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=QUALITY, subsampling=0, optimize=True)
    data = out.getvalue()
    return imaging.stamp(data, ".jpg", stamp) if stamp else data
