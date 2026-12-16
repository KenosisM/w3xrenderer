from __future__ import annotations

import os
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

from .core import load_app_config, resolve_config_path


class ShpError(RuntimeError):
    pass


def imageshaper_exe() -> Path:
    cfg = load_app_config()
    raw = str(cfg.get("imageshaper_exe") or "bin/ImageShaper/ImageShaper.exe").strip()
    exe = resolve_config_path(raw)
    if not exe.is_file():
        raise ShpError("ImageShaper.exe not found: " + str(exe))
    return exe


def validate_shp(path: Path, expected_frames: int | None = None) -> dict:
    """Validate the RA2 SHP header/frame table written by ImageShaper."""
    data = path.read_bytes()
    if len(data) < 8:
        raise ShpError("SHP output is too short: " + str(path))
    zero, width, height, count = struct.unpack_from("<4H", data, 0)
    if zero != 0 or count == 0:
        raise ShpError("Invalid SHP header: " + str(path))
    if expected_frames is not None and count != int(expected_frames):
        raise ShpError(
            "SHP frame count mismatch: expected %d, got %d" % (int(expected_frames), count)
        )
    if 8 + 24 * count > len(data):
        raise ShpError("SHP frame table is truncated: " + str(path))
    empty = 0
    for i in range(count):
        _, _, cx, cy, _ = struct.unpack_from("<4HB", data, 8 + i * 24)
        offset = struct.unpack_from("<I", data, 8 + i * 24 + 20)[0]
        if cx == 0 or cy == 0 or offset == 0:
            empty += 1
        if offset and offset > len(data):
            raise ShpError("SHP frame %d offset is outside the file" % i)
    if empty:
        raise ShpError("SHP contains %d empty frames; SHP Builder cannot open it" % empty)
    return {"width": width, "height": height, "frames": count}


def _palette_bytes(palette_path: Path) -> bytes:
    raw = palette_path.read_bytes()
    if len(raw) < 768:
        raise ShpError("palette must contain at least 768 bytes: " + str(palette_path))
    return raw[:768]


def _pick_sentinel(raw: bytes) -> tuple[int, int, int]:
    """Pick an unused 6-bit RGB value for the transparent palette entry."""
    used = {tuple(raw[i * 3:i * 3 + 3]) for i in range(1, 256)}
    preferred = [(63, 0, 63), (0, 63, 63), (63, 63, 0), (63, 0, 0), (0, 63, 0), (0, 0, 63)]
    for q in preferred:
        if q not in used:
            return q
    for r in range(64):
        for g in range(64):
            for b in range(64):
                if (r, g, b) not in used:
                    return r, g, b
    raise ShpError("could not find an unused transparent palette key")


def _image_palette(raw: bytes, sentinel: tuple[int, int, int]) -> np.ndarray:
    """Palette as ImageShaper will see it (6-bit entries expanded by *4)."""
    q = np.frombuffer(raw, dtype=np.uint8).reshape(256, 3).astype(np.float64)
    out = q * 4.0
    out[0] = np.asarray(sentinel, dtype=np.float64) * 4.0
    return out


def _nearest_normal_indices(rgb: np.ndarray, palette: np.ndarray) -> np.ndarray:
    """Nearest non-transparent, non-house palette index for each RGB row.

    ImageShaper treats the top-left RGB as the transparent key colour and maps
    opaque black to index 0 when palette[0] is black, which turns black shadow
    frames into zero-size frames.  We therefore pre-index frames ourselves,
    keeping index 0 strictly for alpha=0 pixels.
    """
    normal = np.concatenate([palette[1:16], palette[32:256]], axis=0)
    slots = np.concatenate([np.arange(1, 16), np.arange(32, 256)])
    out = np.empty(len(rgb), dtype=np.uint8)
    for start in range(0, len(rgb), 512):
        part = rgb[start:start + 512][:, None, :]
        pr = normal[None, :, 0]
        pg = normal[None, :, 1]
        pb = normal[None, :, 2]
        red_mean = (pr + part[..., 0]) / 2.0
        dr = (pr - part[..., 0]) ** 2
        dg = (pg - part[..., 1]) ** 2
        db = (pb - part[..., 2]) ** 2
        dist = (2.0 + red_mean / 256.0) * dr + 4.0 * dg + (2.0 + (255.0 - red_mean) / 256.0) * db
        out[start:start + len(part)] = slots[dist.argmin(axis=1)]
    return out


def _write_indexed_frame(src: Path, dst: Path, palette: np.ndarray,
                         house_mask: Path | None = None) -> None:
    rgba = np.asarray(Image.open(src).convert("RGBA"))
    h, w = rgba.shape[:2]
    alpha = rgba[..., 3]
    opaque = alpha > 0
    indices = np.zeros((h, w), dtype=np.uint8)
    if opaque.any():
        colors = rgba[..., :3][opaque]
        unique, inverse = np.unique(colors, axis=0, return_inverse=True)
        mapped = _nearest_normal_indices(unique.astype(np.float64), palette)
        indices[opaque] = mapped[inverse]
    if house_mask is not None and Path(house_mask).is_file():
        mask = Image.open(house_mask).convert("L").resize((w, h), Image.Resampling.NEAREST)
        house = alpha > 0
        # M3 team-color masks are soft (anti-aliased/texture alpha).  Use the
        # strong portion of the mask, not a 50% binary threshold.
        house &= np.asarray(mask, dtype=np.uint8) >= 48
        if house.any():
            ramp = palette[16:32] if palette.shape[0] >= 32 else palette[16:]
            ramp_luma = ramp @ np.array([0.2126, 0.7152, 0.0722])
            rgb = rgba[..., :3].astype(np.float64)
            luma = rgb @ np.array([0.2126, 0.7152, 0.0722])
            nearest = np.abs(luma[..., None] - ramp_luma[None, None, :]).argmin(axis=2) + 16
            indices[house] = nearest[house]
    out = Image.fromarray(indices, mode="P")
    out.putpalette([int(v) for color in palette for v in color])
    out.save(dst, format="PNG")


def _reset_permissions(path: Path) -> None:
    """Restore inherited ACLs.

    ImageShaper writes its SHP with a protected ACL (only SYSTEM, the
    Administrators group and OWNER RIGHTS), so a normal user token cannot open
    the file.  Resetting to the parent's inherited ACL makes the output usable.
    """
    if os.name != "nt":
        return
    proc = subprocess.run(
        ["icacls", str(path), "/reset"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode not in (0, None):
        detail = (proc.stdout or "").strip() or (proc.stderr or "").strip()
        raise ShpError("could not reset SHP permissions: " + (detail or str(path)))


def create_shp(palette_path: Path, frame_paths: list[Path], output_path: Path,
               exe: Path | None = None, house_masks: list[Path | None] | None = None) -> dict:
    """Convert ordered RGBA PNG frames to one RLE-Zero SHP using ImageShaper.

    ImageShaper's command line takes an input wildcard and an *output folder*;
    the SHP filename is derived from the first input filename.  We therefore
    stage indexed copies named frame_00000.png... and move frame.shp to the
    requested final name.  Frames are pre-indexed with our own alpha-aware
    mapping: ImageShaper's RGB-key transparency would otherwise collapse
    opaque black shadow pixels into transparent index 0 and emit zero-size
    frames that SHP Builder refuses to open.
    """
    exe = Path(exe) if exe is not None else imageshaper_exe()
    palette_path = Path(palette_path)
    output_path = Path(output_path)
    frames = [Path(p) for p in frame_paths]
    if not exe.is_file():
        raise ShpError("ImageShaper.exe not found: " + str(exe))
    if not palette_path.is_file():
        raise ShpError("palette not found: " + str(palette_path))
    if not frames:
        raise ShpError("no frames to pack")
    if len(frames) > 65535:
        raise ShpError("SHP supports at most 65535 frames")
    if house_masks is not None and len(house_masks) != len(frames):
        raise ShpError("house mask count must match frame count")
    missing = [str(p) for p in frames if not p.is_file()]
    if missing:
        raise ShpError("missing frame for SHP: " + missing[0])
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the temporary IN/OUT staging outside the output folder so it is
    # never mistaken for an alternate source of frames.
    stage = Path(tempfile.mkdtemp(prefix="shp_"))
    stage_in = stage / "in"
    stage_out = stage / "out"
    stage_in.mkdir()
    stage_out.mkdir()
    try:
        palette_bytes = _palette_bytes(palette_path)
        sentinel = _pick_sentinel(palette_bytes)
        palette = _image_palette(palette_bytes, sentinel)
        # ImageShaper uses the top-left RGB as its transparency key.  With
        # index 0 normally black, every opaque black shadow pixel becomes
        # transparent and the frame collapses to zero size.  A temporary
        # palette where index 0 is an otherwise unused sentinel keeps black
        # pixels as real, non-zero indices.
        temp_palette = stage / "palette.pal"
        tmp_raw = bytearray(palette_bytes)
        tmp_raw[0:3] = bytes(sentinel)
        temp_palette.write_bytes(bytes(tmp_raw))
        for i, src in enumerate(frames):
            dst = stage_in / ("frame_%05d.png" % i)
            _write_indexed_frame(
                src, dst, palette,
                house_masks[i] if house_masks is not None else None,
            )
        cmd = [
            str(exe),
            "-p=" + str(temp_palette),
            "-i=" + str(stage_in / "frame_*.png"),
            "-o=" + str(stage_out),
            "-c=2",
            "-optcan=0",
            "-centered=0",
            "-split=1",
        ]
        proc = subprocess.run(
            cmd,
            cwd=str(exe.parent),
            capture_output=True,
            text=True,
            timeout=1800,
        )
        made = None
        for candidate in stage_out.iterdir():
            if candidate.is_file() and candidate.suffix.lower() == ".shp":
                made = candidate
                break
        if made is None:
            detail = (proc.stdout or "").strip() or (proc.stderr or "").strip()
            raise ShpError("ImageShaper did not create an SHP: " + (detail[-1000:] or "unknown error"))
        if proc.returncode not in (0, None):
            detail = (proc.stdout or "").strip() or (proc.stderr or "").strip()
            raise ShpError("ImageShaper failed (%s): %s" % (proc.returncode, detail[-1000:]))
        info = validate_shp(made, len(frames))
        try:
            if output_path.exists():
                output_path.unlink()
            os.replace(made, output_path)
        except OSError:
            shutil.move(str(made), str(output_path))
        _reset_permissions(output_path)
        return info
    finally:
        shutil.rmtree(stage, ignore_errors=True)
