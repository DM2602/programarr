"""The overlays drawn onto posters, as fixed designs: a rating badge and a quality badge.

The rating badge follows mdblistarr: one value in a rounded box, coloured by the value (green from 7.0,
amber from 5.0, red below), shown with one decimal on a scale of 10. The quality badge names 4K and the
dynamic range (HDR, or DV for Dolby Vision) in a dark box. Both are measured against the poster's width,
so they look the same on a 1000 or a 2000 pixel poster. Each sits in a corner; two in the same corner
stack, the rating nearer the edge. Shapes are drawn four times larger and scaled down for clean edges.
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

FONTS = Path(__file__).resolve().parent.parent / "assets" / "fonts"
BOLD = FONTS / "HankenGrotesk-Bold.ttf"

CORNERS = ("tl", "tr", "bl", "br")
SIZES = {"s": 0.8, "m": 1.0, "l": 1.25}
HEIGHT = 0.1  # badge height against the poster's width, size m
MARGIN = 0.035  # from the poster's edges
GAP = 0.02  # between two badges in one corner
SUPERSAMPLE = 4
QUALITY = 92
VERSION = 2  # raise when the drawing changes: posters drawn with an older version are drawn again
RATIO = 2 / 3  # Plex shows posters at 2:3 and crops other shapes to the middle

GREEN = (24, 150, 82)
AMBER = (242, 172, 18)
RED = (209, 58, 46)
WHITE = (255, 255, 255)
INK = (28, 22, 4)  # text on amber
DARK = (14, 14, 18, 214)  # the quality badge


@dataclass(frozen=True)
class Badge:
    kind: str  # "rating" or "quality"
    corner: str
    size: str
    parts: tuple[str, ...]  # rating: ("7.8",); quality: ("4K", "DV")
    fill: tuple[int, ...]
    color: tuple[int, int, int]

    def signature(self) -> list:
        return [self.kind, self.corner, self.size, list(self.parts), list(self.fill)]


def rating_text(value: float) -> str:
    return f"{value:.1f}"


def rating_colors(value: float) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Fill and text colour for a value on the scale of 10."""
    if value >= 7.0:
        return GREEN, WHITE
    if value >= 5.0:
        return AMBER, INK
    return RED, WHITE


def rating_badge(value: float, corner: str = "tl", size: str = "m") -> Badge:
    value = round(float(value), 1)
    fill, color = rating_colors(value)
    return Badge("rating", corner, size, (rating_text(value),), fill, color)


def quality_parts(video: str | None, dovi: bool = True) -> tuple[str, ...]:
    """'4k,hdr,dovi' -> ("4K", "DV"): resolution first, then the best dynamic range. Without dovi,
    Dolby Vision shows as the HDR it is."""
    flags = set(filter(None, (video or "").split(",")))
    parts = []
    if "4k" in flags:
        parts.append("4K")
    if dovi and "dovi" in flags:
        parts.append("DV")
    elif "hdr" in flags or "dovi" in flags:
        parts.append("HDR")
    return tuple(parts)


def quality_badge(video: str | None, corner: str = "tr", size: str = "m", dovi: bool = True) -> Badge | None:
    parts = quality_parts(video, dovi)
    return Badge("quality", corner, size, parts, DARK, WHITE) if parts else None


@lru_cache(maxsize=32)
def _font(px: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(BOLD), max(6, px))


def _text_box(font: ImageFont.FreeTypeFont, text: str) -> tuple[int, int, int, int]:
    return font.getbbox(text, anchor="ls")


def _badge_layer(badge: Badge, poster_width: int) -> Image.Image:
    """One badge at its final size, with transparent surroundings."""
    s = SUPERSAMPLE
    height = max(8, round(HEIGHT * SIZES.get(badge.size, 1.0) * poster_width))
    h = height * s
    if badge.kind == "rating":
        font = _font(round(h * 0.6))
        pad = round(h * 0.3)
    else:
        font = _font(round(h * 0.48))
        pad = round(h * 0.32)
    # Digits and capitals sit on the baseline; centre their ink, not the font's line box.
    cap = _text_box(font, "8")
    cap_height = cap[3] - cap[1]
    widths = [font.getlength(part) for part in badge.parts]
    divider = round(h * 0.05) if len(badge.parts) > 1 else 0
    space = round(h * 0.22)
    inner = sum(widths) + (len(badge.parts) - 1) * (2 * space + divider)
    w = max(round(inner + 2 * pad), round(h * (1.42 if badge.kind == "rating" else 1.2)))
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    fill = badge.fill if len(badge.fill) == 4 else (*badge.fill, 255)
    draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=round(h * 0.24), fill=fill)
    x = (w - inner) / 2
    baseline = (h + cap_height) / 2
    for index, (part, width) in enumerate(zip(badge.parts, widths)):
        draw.text((x, baseline), part, font=font, fill=(*badge.color, 255), anchor="ls")
        x += width
        if index < len(badge.parts) - 1:
            x += space
            line_height = round(h * 0.46)
            top = round((h - line_height) / 2)
            draw.rectangle((round(x), top, round(x) + divider - 1, top + line_height), fill=(255, 255, 255, 110))
            x += divider + space
    return layer.resize((max(1, round(w / s)), height), Image.Resampling.LANCZOS)


def _shadow(layer: Image.Image, blur: float, alpha: float) -> tuple[Image.Image, int]:
    pad = max(2, round(blur * 3))
    shade = Image.new("RGBA", (layer.width + 2 * pad, layer.height + 2 * pad), (0, 0, 0, 0))
    mask = layer.getchannel("A").point(lambda v: round(v * alpha))
    shade.paste((0, 0, 0, 255), (pad, pad), mask)
    return shade.filter(ImageFilter.GaussianBlur(blur)), pad


def visible(width: int, height: int) -> tuple[int, int, int, int]:
    """Left, top, width and height of the part Plex shows: the whole poster at 2:3, else the middle
    2:3 area (a wider poster loses its sides, a taller one its top and bottom)."""
    ratio = width / height
    if ratio > RATIO * 1.01:
        shown = round(height * RATIO)
        return (width - shown) // 2, 0, shown, height
    if ratio < RATIO * 0.99:
        shown = round(width / RATIO)
        return 0, (height - shown) // 2, width, shown
    return 0, 0, width, height


def compose(img: Image.Image, badges: list[Badge]) -> Image.Image:
    """The poster with the badges drawn on (RGB). Size and distance to the edges follow the part
    Plex shows, so every poster looks alike in the apps."""
    base = img.convert("RGBA")
    left, top, width, height = visible(*base.size)
    margin = round(MARGIN * width)
    gap = round(GAP * width)
    offsets = {corner: 0 for corner in CORNERS}
    for badge in sorted(badges, key=lambda b: 0 if b.kind == "rating" else 1):
        layer = _badge_layer(badge, width)
        corner = badge.corner if badge.corner in CORNERS else "tl"
        x = left + (margin if corner[1] == "l" else width - margin - layer.width)
        if corner[0] == "t":
            y = top + margin + offsets[corner]
        else:
            y = top + height - margin - offsets[corner] - layer.height
        offsets[corner] += layer.height + gap
        shade, pad = _shadow(layer, blur=layer.height * 0.12, alpha=0.5)
        base.alpha_composite(shade, (x - pad, y - pad + round(layer.height * 0.04)))
        base.alpha_composite(layer, (x, y))
    return base.convert("RGB")


def render(data: bytes, ext: str, badges: list[Badge], width: int | None = None) -> bytes:
    """Draw the badges on a poster file; JPEG stays JPEG (quality 92), PNG stays PNG. With width the
    poster is first scaled down (previews)."""
    img = Image.open(io.BytesIO(data))
    icc = img.info.get("icc_profile")
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA" if "A" in img.getbands() or img.mode == "P" else "RGB")
    if img.mode == "RGBA":
        background = Image.new("RGB", img.size, (0, 0, 0))
        background.paste(img, mask=img.getchannel("A"))
        img = background
    if width and img.width > width:
        img = img.resize((width, round(img.height * width / img.width)), Image.Resampling.LANCZOS)
    out = compose(img, badges) if badges else img.convert("RGB")
    buffer = io.BytesIO()
    if ext == ".png" and not width:
        out.save(buffer, format="PNG", optimize=True, **({"icc_profile": icc} if icc else {}))
    else:
        out.save(buffer, format="JPEG", quality=QUALITY if not width else 85, optimize=True,
                 **({"icc_profile": icc} if icc else {}))
    return buffer.getvalue()
