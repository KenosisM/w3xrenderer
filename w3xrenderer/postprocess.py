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


POST_STYLES = ("bil9_50_detail", "detail_enhance", "detail_contrast")


def apply_postprocess(image_path: str | Path, style: str = "bil9_50_detail") -> None:
    path = Path(image_path)
    im = Image.open(path).convert("RGBA")
    arr = np.asarray(im, dtype=np.uint8)
    rgb = arr[..., :3].copy()
    alpha = arr[..., 3].copy()
    interior = alpha >= 250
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
