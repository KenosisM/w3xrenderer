"""Optional 2D HD-2D post-processing applied to the classic render.

The classic voxel shell is kept untouched.  The rendered RGBA frame is
edge-preservingly denoised and lightly detail-enhanced before the normal
outline/downsample steps.  OpenCV is used when available; Pillow is the
fallback.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter


POST_STYLES = ("bil9_50_detail", "detail_enhance", "detail_contrast", "normal_surface")


def _smoothstep(a: float, b: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - a) / (b - a), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _normal_aware(rgb: np.ndarray, alpha: np.ndarray, normal: np.ndarray) -> np.ndarray:
    """Blend neighbouring colours only where the camera-space normals agree."""
    n = normal[..., :3].astype(np.float64) / 255.0 * 2.0 - 1.0
    length = np.linalg.norm(n, axis=2)
    valid = (normal[..., 3] > 0) & (length > 0.5)
    n[valid] /= length[valid, None]
    current = rgb.astype(np.float64)
    # Give the centre sample the same weight as the reference shader.
    total = current * 4.2
    weight = np.full(rgb.shape[:2], 4.2, dtype=np.float64)
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        shift = np.roll(current, (dy, dx), axis=(0, 1))
        shift_n = np.roll(n, (dy, dx), axis=(0, 1))
        shift_valid = np.roll(valid, (dy, dx), axis=(0, 1))
        shift_alpha = np.roll(alpha, (dy, dx), axis=(0, 1))
        alignment = np.sum(n * shift_n, axis=2)
        w = _smoothstep(0.32, 0.96, alignment)
        mask = shift_valid & (shift_alpha > 0) & (alpha > 0)
        w *= mask
        total += shift * w[..., None]
        weight += w
    out = total / weight[..., None]
    return np.clip(out, 0, 255).astype(np.uint8)


def _surface_preview(albedo: np.ndarray, alpha: np.ndarray, normal: np.ndarray) -> np.ndarray:
    """Approximate Oreo's screen-space surface shader.

    The unlit palette colour is blended with four normal-aligned neighbours,
    then lit with the fixed preview key light; this is the same idea as
    ``sprite_voxel_shader.wgsl`` but without the native palette material split.
    """
    n = normal[..., :3].astype(np.float64) / 255.0 * 2.0 - 1.0
    length = np.linalg.norm(n, axis=2)
    valid = (normal[..., 3] > 0) & (length > 0.5)
    n[valid] /= length[valid, None]
    source = albedo[..., :3].astype(np.float64) / 255.0
    normal_sum = n * 2.0
    diffuse = source * 4.2
    count = np.full(source.shape[:2], 4.2, dtype=np.float64)
    crease = np.zeros(source.shape[:2], dtype=np.float64)
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        shift_n = np.roll(n, (dy, dx), axis=(0, 1))
        shift_rgb = np.roll(source, (dy, dx), axis=(0, 1))
        shift_valid = np.roll(valid, (dy, dx), axis=(0, 1))
        shift_alpha = np.roll(alpha, (dy, dx), axis=(0, 1))
        alignment = np.sum(n * shift_n, axis=2)
        w = _smoothstep(0.32, 0.96, alignment)
        mask = shift_valid & (shift_alpha > 0) & (alpha > 0)
        w *= mask
        normal_sum += shift_n * w[..., None]
        diffuse += shift_rgb * w[..., None]
        count += w
        delta = np.stack((np.full(alignment.shape, dx), np.full(alignment.shape, -dy),
                          np.zeros(alignment.shape)), axis=2)
        crease += np.maximum(0.0, np.sum((n - shift_n) * delta, axis=2)) * mask
    normal_length = np.linalg.norm(normal_sum, axis=2)
    good = normal_length > 1e-9
    normal_sum[good] /= normal_length[good, None]
    base = diffuse / count[..., None]
    peak = np.max(base, axis=2)
    key = np.array([-0.55, 0.78, 0.48], dtype=np.float64)
    key /= np.linalg.norm(key)
    half = key + np.array([0.0, 0.0, 1.0])
    half /= np.linalg.norm(half)
    wrap = _smoothstep(-0.44, 0.94, np.sum(normal_sum * key, axis=2))
    gloss = (0.085 * np.maximum(np.sum(normal_sum * half, axis=2), 0.0) ** 24
             * _smoothstep(0.17, 0.68, peak))
    ao = 1.0 - np.minimum(0.17, 0.052 * crease)
    shoulder = 1.0 - 0.22 * _smoothstep(0.49, 1.0, peak)
    light = 0.69 + 0.33 * wrap
    out = ao[..., None] * (base * shoulder[..., None] * light[..., None]
                           + gloss[..., None])
    return np.clip(out * 255.0, 0, 255).astype(np.uint8)


def apply_postprocess(image_path: str | Path, style: str = "bil9_50_detail",
                      normal_path: str | Path | None = None,
                      albedo_path: str | Path | None = None) -> None:
    path = Path(image_path)
    im = Image.open(path).convert("RGBA")
    arr = np.asarray(im, dtype=np.uint8)
    rgb = arr[..., :3].copy()
    alpha = arr[..., 3].copy()
    interior = alpha >= 250
    if style == "normal_surface" and normal_path:
        try:
            normal = np.asarray(Image.open(normal_path).convert("RGBA"), dtype=np.uint8)
            if normal.shape[:2] == rgb.shape[:2]:
                if albedo_path:
                    albedo = np.asarray(Image.open(albedo_path).convert("RGBA"), dtype=np.uint8)
                    out = (_surface_preview(albedo, alpha, normal)
                           if albedo.shape[:2] == rgb.shape[:2]
                           else _normal_aware(rgb, alpha, normal))
                else:
                    out = _normal_aware(rgb, alpha, normal)
            else:
                out = rgb.copy()
        except Exception:
            out = rgb.copy()
        filtered = rgb.copy()
        filtered[interior] = out[interior]
        Image.fromarray(np.dstack([filtered, alpha]), "RGBA").save(path)
        return
    try:
        import cv2

        if style == "detail_enhance":
            out = cv2.detailEnhance(rgb, sigma_s=10, sigma_r=0.15)
        elif style == "detail_contrast":
            refined = cv2.detailEnhance(rgb, sigma_s=10, sigma_r=0.15)
            out = cv2.convertScaleAbs(refined, alpha=1.08, beta=8)
        else:
            smooth = cv2.bilateralFilter(rgb, 9, 50, 50)
            out = cv2.detailEnhance(smooth, sigma_s=10, sigma_r=0.15)
    except Exception:
        # Lightweight fallback without OpenCV.
        rgb_im = Image.fromarray(rgb, "RGB")
        rgb_im = rgb_im.filter(ImageFilter.UnsharpMask(radius=2, percent=90, threshold=3))
        if style == "detail_contrast":
            rgb_im = ImageEnhance.Contrast(rgb_im).enhance(1.08)
            rgb_im = ImageEnhance.Brightness(rgb_im).enhance(1.03)
        else:
            rgb_im = ImageEnhance.Contrast(rgb_im).enhance(1.04)
        out = np.asarray(rgb_im, dtype=np.uint8)
    # Keep the source antialiased silhouette pixels; filtering transparent
    # pixels can darken or fringe the outline.  Only the solid interior is
    # replaced with the processed RGB.
    filtered = rgb.copy()
    filtered[interior] = out[interior]
    result = np.dstack([filtered, alpha])
    Image.fromarray(result, "RGBA").save(path)
