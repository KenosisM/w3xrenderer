from __future__ import annotations

import hashlib
import re
from pathlib import Path

import numpy as np
from PIL import Image

from . import palette as pal
from .core import data_root, texture_png

LAYER_LABELS = {
    "house": "所属色",
    "light": "轻损",
    "heavy": "重损",
    "empty_damaged": "空受损",
    "occupied_damaged": "进驻受损",
}

# Material channels that can be overridden by hand. The auto-detected path is
# kept in the texture entry; overrides live in texture["channel_overrides"] so
# "自动" can always restore the scan result.
CHANNEL_LABELS = {
    "diffuse": "漫反射 Diffuse",
    "normal": "法线 Normal",
    "spec": "高光 Spec",
    "emissive": "自发光 Emissive",
    "recolor": "所属色源 Recolor",
}

CHANNEL_FIELDS = {
    "diffuse": "diffuse_path",
    "normal": "normal_path",
    "spec": "spec_path",
    "emissive": "emissive_path",
    "recolor": "recolor_path",
}

# Damage states are separate diffuse maps, not painted masks.  These suffixes
# cover the common C&C3/RA3 naming variants; the normal file itself is always
# shown in the normal tab.
DAMAGE_DIFFUSE_SUFFIXES = {
    "light": ("_L", "L", "_Light", "Light", "_light", "_D1", "D1"),
    "heavy": ("_H", "H", "_Heavy", "Heavy", "_heavy", "_D", "D", "_D2", "D2"),
}

IMAGE_SUFFIXES = {".dds", ".png", ".tga", ".psd", ".jpg", ".jpeg", ".bmp"}


def channel_override(texture: dict, channel: str) -> str:
    overrides = texture.get("channel_overrides") or {}
    value = overrides.get(channel)
    return str(value) if value else ""


def channel_path(texture: dict, channel: str) -> str:
    """Effective source path for a material channel."""
    override = channel_override(texture, channel)
    if override:
        return override
    field = CHANNEL_FIELDS.get(channel)
    return str(texture.get(field) or "") if field else ""


def damage_diffuse_path(texture: dict, layer: str) -> str:
    """Auto-detect the read-only diffuse map for a building damage state."""
    if layer not in ("light", "heavy"):
        return ""
    explicit = (texture.get("damage_diffuse_paths") or {}).get(layer)
    if explicit and Path(explicit).is_file():
        return str(explicit)
    raw = channel_path(texture, "diffuse")
    if not raw:
        return ""
    base = Path(raw)
    parent = base.parent
    stem = base.stem
    exts = []
    for ext in (base.suffix, ".dds", ".png", ".tga", ".psd", ".jpg", ".jpeg", ".bmp"):
        if ext and ext.lower() not in [x.lower() for x in exts]:
            exts.append(ext)
    for suffix in DAMAGE_DIFFUSE_SUFFIXES.get(layer, ()):
        for ext in exts:
            candidate = parent / (stem + suffix + ext)
            if candidate.is_file():
                return str(candidate)
    return ""


def damage_diffuse_info(texture: dict) -> dict:
    out = {}
    for state in ("normal", "light", "heavy"):
        if state == "normal":
            path = channel_path(texture, "diffuse")
        else:
            path = damage_diffuse_path(texture, state)
        out[state] = {
            "path": path,
            "name": Path(path).name if path else "",
            "exists": bool(path and Path(path).is_file()),
        }
    return out


def channel_info(texture: dict) -> dict:
    out = {}
    for channel, label in CHANNEL_LABELS.items():
        field = CHANNEL_FIELDS[channel]
        auto = str(texture.get(field) or "")
        override = channel_override(texture, channel)
        effective = override or auto
        out[channel] = {
            "label": label,
            "auto_path": auto,
            "override_path": override,
            "path": effective,
            "auto_name": Path(auto).name if auto else "",
            "override_name": Path(override).name if override else "",
            "name": Path(effective).name if effective else "",
            "auto_exists": bool(auto and Path(auto).is_file()),
            "override_exists": bool(override and Path(override).is_file()),
            "exists": bool(effective and Path(effective).is_file()),
            "is_override": bool(override),
        }
    return out


def channel_png(project: dict, texture: dict, channel: str) -> str:
    """Effective channel as a cached PNG (normal/spec/emissive safe for Blender)."""
    raw = channel_path(texture, channel)
    if not raw or not Path(raw).is_file():
        return ""
    try:
        return str(texture_png(project["id"], f"{texture['key']}__{channel}", Path(raw), opaque=True))
    except Exception:
        return ""


def safe_key(key: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]+", "_", key or "texture").strip("_")
    return s or "texture"


def project_dir(project_id: str) -> Path:
    p = data_root() / "projects" / project_id
    p.mkdir(parents=True, exist_ok=True)
    return p


def mask_path(project_id: str, texture_key: str, layer: str) -> Path:
    p = project_dir(project_id) / "masks" / safe_key(texture_key) / (layer + ".png")
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def layers_for_project(project: dict) -> list[str]:
    if project.get("inputFormat") == "glb":
        return []
    house_enabled = project.get("houseEnabled", True) is not False
    if project.get("assetType") == "building":
        kind = (project.get("building") or {}).get("kind", "normal")
        # Damage diffuse maps are auto-loaded bases; manual painted damage
        # layers remain available on top for games without damage textures.
        layers = ["empty_damaged", "occupied_damaged"] if kind == "garrison" else ["light", "heavy"]
    else:
        layers = []
    if house_enabled:
        layers.insert(0, "house")
    return layers


def damage_layer_for_state(project: dict, state: str) -> str | None:
    if project.get("assetType") != "building":
        return None
    kind = (project.get("building") or {}).get("kind", "normal")
    if kind == "garrison":
        return {"empty_damaged": "empty_damaged", "occupied_damaged": "occupied_damaged"}.get(state)
    return {"light": "light", "heavy": "heavy"}.get(state)


def material_house_color(house_color: str) -> tuple[int, int, int]:
    return pal.hex_to_rgb(house_color)


HOUSE_BLEND_MODES = ("multiply", "color")


def house_blend_mode(project: dict) -> str:
    mode = str(project.get("houseBlend") or "multiply").lower()
    return mode if mode in HOUSE_BLEND_MODES else "multiply"


def _luminosity(rgb: np.ndarray) -> np.ndarray:
    """Rec.601-style luminosity used by the standard Color blend mode."""
    return rgb[..., 0] * 0.30 + rgb[..., 1] * 0.59 + rgb[..., 2] * 0.11


def _clip_color(rgb: np.ndarray, lum: np.ndarray) -> np.ndarray:
    """Clip a Color-mode result back into [0,1] while keeping luminosity."""
    n = rgb.min(axis=-1)
    x = rgb.max(axis=-1)
    out = rgb
    negative = n < 0.0
    if np.any(negative):
        denom = lum - n
        denom = np.where(np.abs(denom) < 1e-8, 1.0, denom)
        factor = np.where(negative, lum / denom, 0.0)
        adjusted = lum[..., None] + (rgb - lum[..., None]) * factor[..., None]
        out = np.where(negative[..., None], adjusted, out)
    high = x > 1.0
    if np.any(high):
        denom = x - lum
        denom = np.where(np.abs(denom) < 1e-8, 1.0, denom)
        factor = np.where(high, (1.0 - lum) / denom, 0.0)
        adjusted = lum[..., None] + (out - lum[..., None]) * factor[..., None]
        out = np.where(high[..., None], adjusted, out)
    return np.clip(out, 0.0, 1.0)


def blend_house_rgb(base: np.ndarray, house: np.ndarray, mode: str) -> np.ndarray:
    """Recolor base RGB (0..1) by house RGB without flattening its detail.

    multiply = base * house
    color    = hue/saturation of house with luminosity of base
               (standard non-separable Color blend)
    """
    house = np.asarray(house, dtype=np.float32)
    base = np.asarray(base, dtype=np.float32)
    if mode == "color":
        base_lum = _luminosity(base)
        shifted = base_lum[..., None] - _luminosity(house)
        out = house[None, None, :] + shifted
        return _clip_color(out, base_lum)
    return base * house


def composite_texture(
    project: dict,
    texture: dict,
    house_color_on: bool = True,
    damage_layer: str | None = None,
) -> Path | None:
    """Return a cached RGBA PNG with damage/house layers applied.

    Damage layers are stored as full RGBA texture variants. The house mask is a
    greyscale coverage layer applied on top with the current house colour. This
    lets the Blender worker consume a plain diffuse texture and keeps all
    palette/mask rules in one place (the backend).
    """
    pid = project["id"]
    house_color_on = bool(house_color_on and project.get("houseEnabled", True))
    source = None
    layer_file = None
    if damage_layer:
        # A hand-painted damage layer overrides the auto diffuse.  This lets
        # games without damage textures (or extra soot/bullet holes) be
        # painted on top without making the auto-loaded map editable.
        layer_file = mask_path(pid, texture["key"], damage_layer)
        if layer_file.is_file():
            source = layer_file
        else:
            damage_diffuse = damage_diffuse_path(texture, damage_layer)
            if damage_diffuse and Path(damage_diffuse).is_file():
                source = Path(damage_diffuse)
    if source is None:
        raw = channel_path(texture, "diffuse")
        if not raw or not Path(raw).is_file():
            return None
        source = Path(raw)

    house_file = mask_path(pid, texture["key"], "house")
    house_hex = project.get("houseColor", "#7B2FD1")

    # Cache key: source/mask contents (mtime+size) + house colour + toggles.
    def sig(p: Path):
        try:
            st = p.stat()
            return f"{p}:{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            return str(p)
    # Diffuse alpha is deliberately ignored for rendering: some RA3/C&C DDS
    # files store a grayscale mask in alpha while the colored diffuse lives
    # in RGB. Blender premultiplies the image alpha by default, which made the
    # model look black/white. Render an opaque diffuse composite instead.
    blend_mode = house_blend_mode(project)
    parts = [sig(source), sig(house_file) if house_file.is_file() else "-", house_hex,
             "1" if house_color_on else "0", blend_mode, "house-blend-v1"]
    key = hashlib.sha1("|".join(parts).encode("utf-8", "ignore")).hexdigest()[:20]
    out = data_root() / "cache" / "composited" / pid / f"{safe_key(texture['key'])}__{key}.png"
    if out.is_file():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)

    im = Image.open(source).convert("RGBA")
    if house_color_on and house_file.is_file():
        mask = Image.open(house_file).convert("L")
        if mask.size != im.size:
            mask = mask.resize(im.size, Image.Resampling.NEAREST)
        color = material_house_color(house_hex)
        base = np.asarray(im.convert("RGB"), dtype=np.float32) / 255.0
        mask_arr = np.asarray(mask, dtype=np.float32) / 255.0
        recolored = blend_house_rgb(base, np.array(color, dtype=np.float32) / 255.0, blend_mode)
        composed = base * (1.0 - mask_arr[..., None]) + recolored * mask_arr[..., None]
        rgb = Image.fromarray(np.clip(np.rint(composed * 255.0), 0, 255).astype(np.uint8), "RGB")
        im = rgb.convert("RGBA")
    im.putalpha(255)
    im.save(out)
    return out


def build_material_map(project: dict, house_color_on: bool = True,
                       damage_layer: str | None = None) -> dict:
    """Build {mesh_id: {diffuse, normal, spec, emissive}} for the Blender worker."""
    pid = project["id"]
    house_color_on = bool(house_color_on and project.get("houseEnabled", True))
    ignored = set(project.get("ignoredMeshes") or [])
    out = {}
    for tex in project.get("textures", []):
        if not channel_path(tex, "diffuse"):
            continue
        comp = composite_texture(project, tex, house_color_on=house_color_on, damage_layer=damage_layer)
        if comp is None:
            continue
        for mesh_id in tex.get("mesh_ids", []):
            if mesh_id in ignored:
                continue
            out[mesh_id] = {
                "diffuse": str(comp),
                "normal": channel_png(project, tex, "normal"),
                "spec": channel_png(project, tex, "spec"),
                "emissive": channel_png(project, tex, "emissive"),
            }
    return out


def prefill_house_from_recolor(project: dict, texture: dict) -> bool:
    """Fill the house mask of one texture from a valid RecolorTexture alpha channel.

    RA3 uses HCtoBeRemoved* placeholders, which scan_assets already excludes.
    Returns True if a mask was written.
    """
    recolor = channel_path(texture, "recolor")
    if not recolor or not Path(recolor).is_file():
        return False
    im = Image.open(recolor).convert("RGBA")
    alpha = im.getchannel("A")
    diffuse = channel_path(texture, "diffuse")
    if diffuse and Path(diffuse).is_file():
        target = Image.open(diffuse).size
        if alpha.size != target:
            alpha = alpha.resize(target, Image.Resampling.BILINEAR)
    out = mask_path(project["id"], texture["key"], "house")
    alpha.save(out)
    return True


def prefill_m3_house_mask(project: dict, texture: dict) -> bool:
    """Bake the SC2 M3 built-in team-color channel into an editable mask."""
    if project.get("sourceKind") != "m3":
        return False
    raw = channel_path(texture, "diffuse")
    if not raw or not Path(raw).is_file():
        return False
    out = mask_path(project["id"], texture["key"], "house")
    if out.is_file():
        return False
    channel = str(project.get("m3HouseChannel") or "A").strip().upper()
    try:
        im = Image.open(raw).convert("RGBA")
        if channel == "A":
            source = im.getchannel("A")
        elif channel in ("R", "G", "B"):
            source = im.getchannel(channel)
        else:
            return False
        values = 255 - np.asarray(source, dtype=np.uint8)
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(values, "L").save(out)
        return True
    except Exception:
        return False


def ensure_m3_house_masks(project: dict) -> int:
    """Create missing M3 house masks from each material's built-in channel."""
    if project.get("sourceKind") != "m3":
        return 0
    count = 0
    for texture in project.get("textures") or []:
        if prefill_m3_house_mask(project, texture):
            count += 1
    return count


def mask_summary(project: dict, texture: dict) -> dict:
    pid = project["id"]
    out = {}
    for layer in layers_for_project(project):
        out[layer] = mask_path(pid, texture["key"], layer).is_file()
    return out
