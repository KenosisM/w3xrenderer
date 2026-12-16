from __future__ import annotations

import colorsys
from collections import Counter
from pathlib import Path

# Reserved palette layout agreed in docs/DESIGN.md:
#   0        transparent
#   1..15    normal slots
#   16..31   house colour ramp (16 brightest -> 31 darkest)
#   32..239  normal slots
#   240..255 emissive ramp (reserved for M2 / later)
TRANSPARENT_INDEX = 0
HOUSE_START = 16
HOUSE_END = 31
EMISSIVE_START = 240
EMISSIVE_END = 255
TURRET_HOUSE_COLOR = "#7B2FD1"

NORMAL_SLOTS = list(range(1, 16)) + list(range(32, 240))  # 223 slots


def clamp8(v) -> int:
    return max(0, min(255, int(round(v))))


def hex_to_rgb(value: str) -> tuple[int, int, int]:
    s = (value or "#000000").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        raise ValueError("colour must be #RRGGBB")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def rgb_to_hex(rgb) -> str:
    return "#%02X%02X%02X" % (clamp8(rgb[0]), clamp8(rgb[1]), clamp8(rgb[2]))


def palette_empty() -> list[list[int]]:
    return [[0, 0, 0] for _ in range(256)]


def house_ramp(hex_color: str, count: int = 16) -> list[list[int]]:
    """Generate a 16-step brightness ramp for the house colour family.

    Index 16 is the selected colour; index 31 is the darkest step. Saturation and
    hue stay in the chosen family so 16-31 contains only that colour system.
    """
    r, g, b = hex_to_rgb(hex_color)
    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    out = []
    for i in range(count):
        # 16: base value, 31: ~12.5% of base value
        f = 1.0 - (i / max(1, count - 1)) * 0.875
        vv = max(0.0, min(1.0, v * f))
        rr, gg, bb = colorsys.hsv_to_rgb(h, s, vv)
        out.append([clamp8(rr * 255), clamp8(gg * 255), clamp8(bb * 255)])
    return out


def apply_house_ramp(palette: list[list[int]], hex_color: str,
                     clear_reserved: bool = True) -> list[list[int]]:
    ramp = house_ramp(hex_color)
    for i, c in enumerate(ramp):
        palette[HOUSE_START + i] = c
    if clear_reserved:
        palette[TRANSPARENT_INDEX] = [0, 0, 0]
        # Leave the emissive slots reserved until an emissive pass is wired in.
        for i in range(EMISSIVE_START, EMISSIVE_END + 1):
            palette[i] = [0, 0, 0]
    return palette


def fixed_turret_palette(base_palette: list[list[int]]) -> list[list[int]]:
    """Unit palette with the fixed purple house ramp used by turret SHPs.

    The game cannot take a synthesized custom palette for a unit whose turret
    is baked into the body SHP, so turret units keep the unit palette's normal
    colors and only replace 16-31 with the agreed purple family.
    """
    palette = [[int(v) for v in c[:3]] for c in (base_palette or [])[:256]]
    if len(palette) < 256:
        palette = palette_empty()
    apply_house_ramp(palette, TURRET_HOUSE_COLOR, clear_reserved=False)
    return palette


def _quant_key(rgb) -> tuple[int, int, int]:
    # Merge colours that are identical in 6-bit palette space.
    return (int(rgb[0]) >> 2, int(rgb[1]) >> 2, int(rgb[2]) >> 2)


def extract_common_colors(images, limit: int | None = None) -> list[list[int]]:
    """Return the most frequent opaque colours in 6-bit palette colour space.

    This deliberately does not perform a hue-uniformisation pass; it is the
    "XCC-like common colour" behaviour requested for M1.
    """
    if limit is None:
        limit = len(NORMAL_SLOTS)
    counter: Counter = Counter()
    for im in images:
        if im is None:
            continue
        rgba = im.convert("RGBA")
        data = rgba.getdata()
        for r, g, b, a in data:
            if a <= 8:
                continue
            counter[_quant_key((r, g, b))] += 1
    out = []
    for (r6, g6, b6), _count in counter.most_common(limit):
        out.append([clamp8(r6 * 255 / 63), clamp8(g6 * 255 / 63), clamp8(b6 * 255 / 63)])
    return out


def apply_extracted_colors(palette: list[list[int]], colors: list[list[int]]) -> list[list[int]]:
    """Place extracted colours into the normal slots; unused slots duplicate the top colour."""
    cols = list(colors)
    if not cols:
        cols = [[128, 128, 128]]
    used = 0
    for idx in NORMAL_SLOTS:
        if used < len(cols):
            palette[idx] = [clamp8(v) for v in cols[used]]
            used += 1
        else:
            # Duplicate the most frequent extracted colour instead of filling
            # with black, which keeps the nearest-colour quantiser away from
            # the reserved house/emissive areas.
            palette[idx] = [clamp8(v) for v in cols[0]]
    return palette


def palette_from_extraction(colors: list[list[int]], hex_color: str) -> list[list[int]]:
    pal = palette_empty()
    apply_extracted_colors(pal, colors)
    apply_house_ramp(pal, hex_color)
    return pal


def filter_house_colors(colors: list[list[int]], palettes) -> list[list[int]]:
    """Remove extracted colors that collide with a palette's house ramp."""
    keys = set()
    for palette in palettes:
        if not palette or len(palette) < 32:
            continue
        for index in range(HOUSE_START, HOUSE_END + 1):
            keys.add(_quant_key(palette[index]))
    return [c for c in colors if _quant_key(c) not in keys]


def read_pal(path: Path) -> list[list[int]]:
    b = path.read_bytes()
    if len(b) < 768:
        raise ValueError("palette must contain at least 768 bytes")
    pal = []
    for i in range(256):
        r, g, bl = b[i * 3], b[i * 3 + 1], b[i * 3 + 2]
        pal.append([clamp8(r * 255 / 63), clamp8(g * 255 / 63), clamp8(bl * 255 / 63)])
    return pal


def write_pal(path: Path, palette: list[list[int]]) -> None:
    if len(palette) != 256:
        raise ValueError("palette must have 256 colours")
    out = bytearray()
    for r, g, b in palette:
        out += bytes([
            max(0, min(63, int(round(clamp8(r) * 63 / 255)))),
            max(0, min(63, int(round(clamp8(g) * 63 / 255)))),
            max(0, min(63, int(round(clamp8(b) * 63 / 255)))),
        ])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))


def palette_to_lists(palette) -> list[list[int]]:
    return [[clamp8(c[0]), clamp8(c[1]), clamp8(c[2])] for c in palette]
