"""Generates placeholder album-art PNGs so the app has something to display
without needing real music files or network access to fetch real art."""

from __future__ import annotations

import hashlib
import io

from PIL import Image, ImageDraw, ImageFont

SIZE = 500

_PALETTE = [
    (196, 90, 74), (74, 133, 196), (92, 168, 116), (196, 158, 62),
    (140, 94, 176), (76, 175, 175), (196, 106, 154), (110, 120, 140),
]


def _color_for(seed: str) -> tuple[int, int, int]:
    idx = int(hashlib.sha1(seed.encode()).hexdigest(), 16) % len(_PALETTE)
    return _PALETTE[idx]


def make_cover(album: str, artist: str) -> bytes:
    """Render a simple flat-color sleeve with the album/artist name on it."""
    bg = _color_for(album + artist)
    img = Image.new("RGB", (SIZE, SIZE), bg)
    draw = ImageDraw.Draw(img)

    margin = 40
    inner = (margin, margin, SIZE - margin, SIZE - margin)
    draw.rectangle(inner, outline=(255, 255, 255, 60), width=3)

    try:
        title_font = ImageFont.truetype("DejaVuSans-Bold.ttf", 42)
        artist_font = ImageFont.truetype("DejaVuSans.ttf", 28)
    except OSError:
        title_font = ImageFont.load_default()
        artist_font = ImageFont.load_default()

    def wrap(text: str, font, max_width: int) -> list[str]:
        words = text.split()
        lines: list[str] = []
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if draw.textlength(candidate, font=font) <= max_width:
                current = candidate
            else:
                if current:
                    lines.append(current)
                current = word
        if current:
            lines.append(current)
        return lines or [text]

    text_width = SIZE - margin * 2 - 20
    title_lines = wrap(album, title_font, text_width)
    artist_lines = wrap(artist, artist_font, text_width)

    total_height = len(title_lines) * 52 + 12 + len(artist_lines) * 34
    y = (SIZE - total_height) // 2

    for line in title_lines:
        w = draw.textlength(line, font=title_font)
        draw.text(((SIZE - w) / 2, y), line, font=title_font, fill=(255, 255, 255))
        y += 52

    y += 12
    for line in artist_lines:
        w = draw.textlength(line, font=artist_font)
        draw.text(((SIZE - w) / 2, y), line, font=artist_font, fill=(255, 255, 255, 220))
        y += 34

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
