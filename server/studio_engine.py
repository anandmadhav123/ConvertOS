"""ConvertOS Studio Editor & Multi-Image Composition Engine:
- Interactive Crop, Straighten, Rotate, Flip
- Apple-style Photo Filters & Fine Tone Adjustments (Brightness, Contrast, Saturation, Sharpness, Vignette)
- Smart Backdrop Removal (edge-seeded flood-fill + soft feathered alpha)
- Privacy Blur / Mosaic Pixelate Regions
- Rounded Corners / Circle Cutout & Studio Frame Borders
- Watermark Stamps (Apple SFNS / Helvetica TrueType, 9-point & Tiled Diagonal)
- Dominant Color Palette & EXIF Metadata Inspector
- Multi-Image Composer: Merge to PDF, Animated GIF Maker, Grid / Strip Collage
"""

import math
import os
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import ExifTags, Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from converter import ensure_pixel_budget, flatten_alpha, hex_to_rgb, open_any_image, sanitize_base_name
from formats import FORMAT_MAP
from verifier import enforce_quality_gate

MAX_BORDER_PX = 1000

FONT_CANDIDATES = [
    "/System/Library/Fonts/SFNS.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]


def load_system_font(px_size: int) -> ImageFont.FreeTypeFont:
    sz = max(12, int(px_size))
    for fp in FONT_CANDIDATES:
        if os.path.isfile(fp):
            try:
                return ImageFont.truetype(fp, sz)
            except Exception:
                continue
    return ImageFont.load_default()


def _gcd(a: int, b: int) -> int:
    while b:
        a, b = b, a % b
    return max(1, a)


def inspect_image_details(source_path: Path, temp_dir: Path) -> Dict[str, Any]:
    """Extract dominant 6-color hex palette and readable EXIF/technical metadata."""
    img, meta = open_any_image(source_path, temp_dir, load_pixels=False)

    # Extract readable EXIF fields before pixel ops
    exif_summary: Dict[str, str] = {}
    try:
        raw_exif = img.getexif()
        wanted = {
            "Make": "Camera Make",
            "Model": "Camera Model",
            "DateTimeOriginal": "Date Taken",
            "DateTime": "Modified",
            "Software": "Software",
            "Orientation": "Orientation",
            "ExposureTime": "Exposure",
            "FNumber": "Aperture",
            "ISOSpeedRatings": "ISO",
            "FocalLength": "Focal Length",
            "LensModel": "Lens",
        }
        if raw_exif:
            for tag_id, val in raw_exif.items():
                name = ExifTags.TAGS.get(tag_id, str(tag_id))
                if name in wanted and val is not None:
                    s = str(val).strip()
                    if s:
                        exif_summary[wanted[name]] = s[:64]
    except Exception:
        pass

    dpi_raw = img.info.get("dpi")
    dpi_str = f"{round(dpi_raw[0])} × {round(dpi_raw[1])} DPI" if dpi_raw else "Not embedded (72 DPI)"

    w, h = img.width, img.height
    g = _gcd(w, h)
    aspect_str = f"{w // g}:{h // g}" if (w // g) <= 32 and (h // g) <= 32 else f"{w / max(1, h):.2f}:1"

    # Extract dominant color palette efficiently via thumbnail + quantize
    if max(w, h) > 2000 and img.format == "JPEG":
        img.draft("RGB", (600, 600))
    img.load()
    thumb = img.convert("RGB")
    thumb.thumbnail((160, 160), Image.Resampling.BILINEAR)
    pal_img = thumb.quantize(colors=6, method=Image.Quantize.MEDIANCUT)
    palette_data = pal_img.getpalette() or []
    counts = sorted(pal_img.getcolors() or [], reverse=True)
    total_px = sum(c for c, _ in counts) or 1

    colors: List[Dict[str, Any]] = []
    for cnt, idx in counts[:6]:
        r = palette_data[idx * 3]
        g_c = palette_data[idx * 3 + 1]
        b = palette_data[idx * 3 + 2]
        hex_code = f"#{r:02X}{g_c:02X}{b:02X}"
        colors.append({
            "hex": hex_code,
            "rgb": f"rgb({r}, {g_c}, {b})",
            "percent": round((cnt / total_px) * 100, 1),
        })

    img.close()

    return {
        "width": w,
        "height": h,
        "megapixels": round((w * h) / 1_000_000, 2),
        "aspectRatio": aspect_str,
        "format": meta["format"].upper(),
        "colorMode": meta["mode"],
        "hasAlpha": meta["hasAlpha"],
        "dpi": dpi_str,
        "fileSize": source_path.stat().st_size,
        "palette": colors,
        "exif": exif_summary,
    }


def remove_backdrop_smart(
    img: Image.Image,
    tolerance: int = 34,
    bg_replace: str = "transparent",
    mode: str = "auto",
) -> Image.Image:
    """Corner-seeded flood-fill + feathered alpha backdrop removal for studio portraits, walls & logos."""
    rgba = img.convert("RGBA")
    arr = np.asarray(rgba, dtype=np.float32)
    h, w, _ = arr.shape

    tol = max(8.0, min(140.0, float(tolerance) * 1.45))
    feather_hi = tol * 1.32

    if mode == "portrait":
        # Sample upper wall corners/edges (never bottom corners where clothing sits)
        top_h = max(2, min(8, h // 16))
        p = max(2, min(8, w // 16))
        patch_list = [
            arr[:top_h, :p, :3].reshape(-1, 3),
            arr[:top_h, w - p:, :3].reshape(-1, 3),
            arr[:top_h, max(0, w // 8):min(w, w // 8 + p), :3].reshape(-1, 3),
            arr[:top_h, max(0, (7 * w) // 8 - p):min(w, (7 * w) // 8), :3].reshape(-1, 3),
        ]
        bg_color = np.median(np.concatenate(patch_list, axis=0), axis=0)

        # Chroma-weighted distance handles subtle wall shadows without eroding skin/hair edges
        diff = arr[:, :, :3] - bg_color
        dl = np.mean(diff, axis=-1)
        dc = np.sqrt(np.mean((diff - dl[..., None]) ** 2, axis=-1))
        dist = np.sqrt((0.72 * dl) ** 2 + (2.25 * dc) ** 2)

        # Protect center facial oval so highlights never bridge into cheeks/forehead
        yy, xx = np.ogrid[:h, :w]
        ell = ((xx / max(1.0, float(w)) - 0.50) / 0.21) ** 2 + ((yy / max(1.0, float(h)) - 0.43) / 0.26) ** 2
        edge_scale = np.where(ell < 0.85, 0.35, 1.0).astype(np.float32)
    else:
        # Sample reference background color from the 4 corners (5x5 patches)
        p = max(1, min(6, w // 20, h // 20))
        corner_patches = np.concatenate([
            arr[:p, :p, :3].reshape(-1, 3),
            arr[:p, w - p:, :3].reshape(-1, 3),
            arr[h - p:, :p, :3].reshape(-1, 3),
            arr[h - p:, w - p:, :3].reshape(-1, 3),
        ], axis=0)
        bg_color = np.median(corner_patches, axis=0)
        diff = arr[:, :, :3] - bg_color
        dist = np.sqrt(np.sum(diff * diff, axis=-1))
        edge_scale = 1.0

    # Fast edge-connected flood-fill from image borders
    candidate = dist <= (feather_hi * edge_scale)
    visited = np.zeros((h, w), dtype=bool)
    queue: deque = deque()

    # Seed border pixels that match background
    for x in range(w):
        if candidate[0, x]:
            visited[0, x] = True
            queue.append((0, x))
        if candidate[h - 1, x] and not visited[h - 1, x]:
            visited[h - 1, x] = True
            queue.append((h - 1, x))
    for y in range(1, h - 1):
        if candidate[y, 0]:
            visited[y, 0] = True
            queue.append((y, 0))
        if candidate[y, w - 1] and not visited[y, w - 1]:
            visited[y, w - 1] = True
            queue.append((y, w - 1))

    while queue:
        cy, cx = queue.popleft()
        if cy > 0 and candidate[cy - 1, cx] and not visited[cy - 1, cx]:
            visited[cy - 1, cx] = True
            queue.append((cy - 1, cx))
        if cy + 1 < h and candidate[cy + 1, cx] and not visited[cy + 1, cx]:
            visited[cy + 1, cx] = True
            queue.append((cy + 1, cx))
        if cx > 0 and candidate[cy, cx - 1] and not visited[cy, cx - 1]:
            visited[cy, cx - 1] = True
            queue.append((cy, cx - 1))
        if cx + 1 < w and candidate[cy, cx + 1] and not visited[cy, cx + 1]:
            visited[cy, cx + 1] = True
            queue.append((cy, cx + 1))

    # Build soft anti-aliased alpha mask
    alpha = arr[:, :, 3].copy()
    soft = np.clip((dist - (tol * edge_scale) * 0.72) / np.maximum(1.0, (feather_hi - tol * 0.72) * edge_scale), 0.0, 1.0)
    alpha = np.where(visited, alpha * soft, alpha)

    out_arr = arr.copy()
    out_arr[:, :, 3] = np.clip(alpha, 0, 255)
    cutout = Image.fromarray(out_arr.astype(np.uint8), mode="RGBA")
    # Slight smooth on alpha channel to eliminate jagged pixels
    r_ch, g_ch, b_ch, a_ch = cutout.split()
    a_ch = a_ch.filter(ImageFilter.GaussianBlur(radius=0.75 if mode == "portrait" else 0.6))
    cutout = Image.merge("RGBA", (r_ch, g_ch, b_ch, a_ch))

    if bg_replace and bg_replace != "transparent":
        return flatten_alpha(cutout, bg_replace).convert("RGBA")
    return cutout


def apply_photo_filter(img: Image.Image, preset: str) -> Image.Image:
    if not preset or preset == "none":
        return img

    has_alpha = img.mode == "RGBA"
    alpha = img.split()[3] if has_alpha else None
    rgb = img.convert("RGB")

    if preset == "vivid":
        rgb = ImageEnhance.Color(rgb).enhance(1.32)
        rgb = ImageEnhance.Contrast(rgb).enhance(1.12)
    elif preset == "warm":
        arr = np.asarray(rgb, dtype=np.float32)
        arr[:, :, 0] = np.clip(arr[:, :, 0] * 1.10 + 6, 0, 255)
        arr[:, :, 1] = np.clip(arr[:, :, 1] * 1.03 + 2, 0, 255)
        arr[:, :, 2] = np.clip(arr[:, :, 2] * 0.90, 0, 255)
        rgb = Image.fromarray(arr.astype(np.uint8), mode="RGB")
    elif preset == "cool":
        arr = np.asarray(rgb, dtype=np.float32)
        arr[:, :, 0] = np.clip(arr[:, :, 0] * 0.91, 0, 255)
        arr[:, :, 1] = np.clip(arr[:, :, 1] * 1.01, 0, 255)
        arr[:, :, 2] = np.clip(arr[:, :, 2] * 1.12 + 6, 0, 255)
        rgb = Image.fromarray(arr.astype(np.uint8), mode="RGB")
    elif preset == "noir":
        rgb = ImageOps.grayscale(rgb).convert("RGB")
        rgb = ImageEnhance.Contrast(rgb).enhance(1.42)
        rgb = ImageEnhance.Brightness(rgb).enhance(0.95)
    elif preset == "mono":
        rgb = ImageOps.grayscale(rgb).convert("RGB")
    elif preset == "fade":
        arr = np.asarray(rgb, dtype=np.float32)
        arr = arr * 0.84 + 26.0
        rgb = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")
        rgb = ImageEnhance.Color(rgb).enhance(0.82)
    elif preset == "sepia":
        arr = np.asarray(rgb, dtype=np.float32)
        r = arr[:, :, 0] * 0.393 + arr[:, :, 1] * 0.769 + arr[:, :, 2] * 0.189
        g = arr[:, :, 0] * 0.349 + arr[:, :, 1] * 0.686 + arr[:, :, 2] * 0.168
        b = arr[:, :, 0] * 0.272 + arr[:, :, 1] * 0.534 + arr[:, :, 2] * 0.131
        rgb = Image.fromarray(np.clip(np.stack([r, g, b], axis=-1), 0, 255).astype(np.uint8), mode="RGB")
    elif preset == "dramatic":
        rgb = ImageEnhance.Contrast(rgb).enhance(1.30)
        rgb = ImageEnhance.Color(rgb).enhance(0.75)
        rgb = ImageEnhance.Brightness(rgb).enhance(0.94)

    if has_alpha and alpha is not None:
        return Image.merge("RGBA", (*rgb.split(), alpha))
    return rgb


def apply_vignette(img: Image.Image, amount: float) -> Image.Image:
    if amount <= 0:
        return img
    strength = max(0.0, min(1.0, amount / 100.0)) * 0.78
    rgba = img.convert("RGBA")
    arr = np.asarray(rgba, dtype=np.float32)
    h, w, _ = arr.shape
    y = np.linspace(-1.0, 1.0, h, dtype=np.float32)[:, None]
    x = np.linspace(-1.0, 1.0, w, dtype=np.float32)[None, :]
    r = np.sqrt(x * x + y * y)
    mask = np.clip(1.0 - np.clip((r - 0.55) / 0.95, 0.0, 1.0) ** 2 * strength, 0.15, 1.0)
    arr[:, :, :3] *= mask[:, :, None]
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGBA")


def apply_privacy_regions(img: Image.Image, regions: List[Dict[str, Any]]) -> Image.Image:
    """Apply Gaussian Blur or Mosaic Pixelate over user-drawn normalized rectangles."""
    if not regions:
        return img
    out = img.copy()
    iw, ih = out.width, out.height

    for reg in regions:
        rx = max(0.0, min(1.0, float(reg.get("x", 0))))
        ry = max(0.0, min(1.0, float(reg.get("y", 0))))
        rw = max(0.01, min(1.0 - rx, float(reg.get("w", 0))))
        rh = max(0.01, min(1.0 - ry, float(reg.get("h", 0))))

        left = int(round(rx * iw))
        top = int(round(ry * ih))
        right = max(left + 2, min(iw, int(round((rx + rw) * iw))))
        bottom = max(top + 2, min(ih, int(round((ry + rh) * ih))))

        patch = out.crop((left, top, right, bottom))
        mode = str(reg.get("mode", "blur"))
        strength = str(reg.get("strength", "medium"))

        if mode == "pixelate":
            block_ratio = {"light": 0.06, "medium": 0.035, "strong": 0.018}.get(strength, 0.035)
            pw = max(3, int(round(patch.width * block_ratio)))
            ph = max(3, int(round(patch.height * block_ratio)))
            patch = patch.resize((pw, ph), Image.Resampling.BILINEAR).resize(
                (patch.width, patch.height), Image.Resampling.NEAREST
            )
        else:
            rad = max(3, int(round(min(iw, ih) * {"light": 0.014, "medium": 0.028, "strong": 0.055}.get(strength, 0.028))))
            patch = patch.filter(ImageFilter.GaussianBlur(radius=rad))

        out.paste(patch, (left, top))
    return out


def apply_corner_radius(img: Image.Image, radius_pct: int) -> Image.Image:
    if radius_pct <= 0:
        return img
    rgba = img.convert("RGBA")
    w, h = rgba.size
    mask = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(mask)
    if radius_pct >= 50:
        # Full circle / ellipse cutout
        draw.ellipse([0, 0, w - 1, h - 1], fill=255)
    else:
        rad = int(round(min(w, h) * (radius_pct / 100.0)))
        draw.rounded_rectangle([0, 0, w - 1, h - 1], radius=rad, fill=255)

    r, g, b, a = rgba.split()
    combined_a = Image.fromarray(
        ((np.asarray(a, dtype=np.float32) * np.asarray(mask, dtype=np.float32)) / 255.0).astype(np.uint8),
        mode="L",
    )
    return Image.merge("RGBA", (r, g, b, combined_a))


def apply_watermark(
    img: Image.Image,
    text: str,
    position: str = "bottom-right",
    opacity: int = 45,
    size_key: str = "md",
    color_key: str = "white",
) -> Image.Image:
    clean = (text or "").strip()
    if not clean:
        return img

    rgba = img.convert("RGBA")
    w, h = rgba.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    size_scale = {"sm": 0.032, "md": 0.052, "lg": 0.082}.get(size_key, 0.052)
    font = load_system_font(max(16, int(min(w, h) * size_scale)))

    alpha_val = max(15, min(245, int(round((opacity / 100.0) * 255))))
    color_map = {
        "white": (255, 255, 255, alpha_val),
        "dark": (28, 28, 30, alpha_val),
        "accent": (10, 132, 255, alpha_val),
    }
    fill = color_map.get(color_key, (255, 255, 255, alpha_val))
    shadow = (0, 0, 0, int(alpha_val * 0.45)) if color_key != "dark" else (255, 255, 255, int(alpha_val * 0.35))

    bbox = draw.textbbox((0, 0), clean, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]

    if position == "tile":
        # Tiled diagonal repeating watermark across entire image
        diag_size = int(math.hypot(w, h)) + 200
        tile_layer = Image.new("RGBA", (diag_size, diag_size), (0, 0, 0, 0))
        td = ImageDraw.Draw(tile_layer)
        step_x = max(tw + 90, int(w * 0.36))
        step_y = max(th + 90, int(h * 0.28))
        for row_idx, y in enumerate(range(0, diag_size, step_y)):
            offset_x = (step_x // 2) if (row_idx % 2 == 1) else 0
            for x in range(-step_x, diag_size, step_x):
                td.text((x + offset_x + 2, y + 2), clean, font=font, fill=shadow)
                td.text((x + offset_x, y), clean, font=font, fill=fill)
        rotated = tile_layer.rotate(30, resample=Image.Resampling.BICUBIC)
        cx = (rotated.width - w) // 2
        cy = (rotated.height - h) // 2
        cropped_tile = rotated.crop((cx, cy, cx + w, cy + h))
        return Image.alpha_composite(rgba, cropped_tile)

    pad = max(16, int(min(w, h) * 0.04))
    pos_coords = {
        "top-left": (pad, pad),
        "top-center": ((w - tw) // 2, pad),
        "top-right": (w - tw - pad, pad),
        "center": ((w - tw) // 2, (h - th) // 2),
        "bottom-left": (pad, h - th - pad),
        "bottom-center": ((w - tw) // 2, h - th - pad),
        "bottom-right": (w - tw - pad, h - th - pad),
    }
    x, y = pos_coords.get(position, (w - tw - pad, h - th - pad))
    draw.text((x + 2, y + 2), clean, font=font, fill=shadow)
    draw.text((x, y), clean, font=font, fill=fill)
    return Image.alpha_composite(rgba, overlay)


def process_studio_edit(
    source_path: Path,
    original_name: str,
    edit: Dict[str, Any],
    outputs_root: Path,
) -> Dict[str, Any]:
    started = time.perf_counter()

    conversion_id = str(uuid.uuid4())
    out_dir = outputs_root / conversion_id
    out_dir.mkdir(parents=True, exist_ok=True)

    img, _ = open_any_image(source_path, out_dir, load_pixels=False)
    if max(img.width, img.height) > 4500:
        if img.format == "JPEG":
            img.draft("RGB", (4500, 4500))
        img.load()
        img.thumbnail((4500, 4500), Image.Resampling.LANCZOS)
    else:
        img.load()

    img = ImageOps.exif_transpose(img).convert("RGBA")

    # 1. Coarse rotation + flips + fine straighten
    rotate_deg = int(edit.get("rotate", 0)) % 360
    if rotate_deg == 90:
        img = img.transpose(Image.Transpose.ROTATE_270)
    elif rotate_deg == 180:
        img = img.transpose(Image.Transpose.ROTATE_180)
    elif rotate_deg == 270:
        img = img.transpose(Image.Transpose.ROTATE_90)

    if edit.get("flipH"):
        img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if edit.get("flipV"):
        img = img.transpose(Image.Transpose.FLIP_TOP_BOTTOM)

    straighten = float(edit.get("straighten", 0.0))
    if abs(straighten) > 0.05:
        img = img.rotate(-straighten, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=(0, 0, 0, 0))

    # 2. Crop normalized box [0..1]
    crop = edit.get("crop") or {}
    if crop:
        iw, ih = img.width, img.height
        cx = max(0.0, min(1.0, float(crop.get("x", 0.0))))
        cy = max(0.0, min(1.0, float(crop.get("y", 0.0))))
        cw = max(0.05, min(1.0 - cx, float(crop.get("width", 1.0))))
        ch = max(0.05, min(1.0 - cy, float(crop.get("height", 1.0))))
        left = int(round(cx * iw))
        top = int(round(cy * ih))
        right = max(left + 2, min(iw, int(round((cx + cw) * iw))))
        bottom = max(top + 2, min(ih, int(round((cy + ch) * ih))))
        img = img.crop((left, top, right, bottom))

    # 3. Smart Backdrop Removal
    if edit.get("removeBg"):
        img = remove_backdrop_smart(
            img,
            tolerance=int(edit.get("bgTolerance", 34)),
            bg_replace=str(edit.get("bgReplace", "transparent")),
        )

    # 4. Photo Filter Preset
    img = apply_photo_filter(img, str(edit.get("filter", "none")))

    # 5. Fine Tone Adjustments
    alpha_ch = img.split()[3]
    rgb = img.convert("RGB")
    brightness = float(edit.get("brightness", 1.0))
    contrast = float(edit.get("contrast", 1.0))
    saturation = float(edit.get("saturation", 1.0))
    sharpness = float(edit.get("sharpness", 1.0))
    if abs(brightness - 1.0) > 0.01:
        rgb = ImageEnhance.Brightness(rgb).enhance(brightness)
    if abs(contrast - 1.0) > 0.01:
        rgb = ImageEnhance.Contrast(rgb).enhance(contrast)
    if abs(saturation - 1.0) > 0.01:
        rgb = ImageEnhance.Color(rgb).enhance(saturation)
    if abs(sharpness - 1.0) > 0.01:
        rgb = ImageEnhance.Sharpness(rgb).enhance(sharpness)
    img = Image.merge("RGBA", (*rgb.split(), alpha_ch))

    vignette = float(edit.get("vignette", 0))
    if vignette > 0:
        img = apply_vignette(img, vignette)

    # 6. Privacy Blur / Mosaic Pixelate boxes
    blur_regions = edit.get("blurRegions") or []
    if blur_regions:
        img = apply_privacy_regions(img, blur_regions)

    # 7. Watermark
    wm_text = str(edit.get("watermarkText", "")).strip()
    if wm_text:
        img = apply_watermark(
            img,
            text=wm_text,
            position=str(edit.get("watermarkPosition", "bottom-right")),
            opacity=int(edit.get("watermarkOpacity", 45)),
            size_key=str(edit.get("watermarkSize", "md")),
            color_key=str(edit.get("watermarkColor", "white")),
        )

    # 8. Corner Radius / Circle Cutout
    corner_radius = int(edit.get("cornerRadius", 0))
    if corner_radius > 0:
        img = apply_corner_radius(img, corner_radius)

    # 9. Optional Studio Border Frame (UI offers 0/12/28 px; clamp so the canvas can't be inflated arbitrarily)
    border_px = max(0, min(MAX_BORDER_PX, int(edit.get("borderWidth", 0))))
    if border_px > 0:
        ensure_pixel_budget(img.width + border_px * 2, img.height + border_px * 2, "Framed output")
        b_col = hex_to_rgb(str(edit.get("borderColor", "#FFFFFF")))
        framed = Image.new("RGBA", (img.width + border_px * 2, img.height + border_px * 2), (*b_col, 255))
        framed.paste(img, (border_px, border_px), mask=img.split()[3])
        img = framed

    # 10. Save Output
    out_fmt = str(edit.get("outputFormat", "png")).lower()
    if out_fmt not in ("png", "webp", "jpeg", "avif"):
        out_fmt = "png"
    # Auto-upgrade JPEG -> PNG when transparent cutout is active so alpha is preserved
    needs_alpha = corner_radius > 0 or (edit.get("removeBg") and edit.get("bgReplace", "transparent") == "transparent")
    if needs_alpha and out_fmt == "jpeg":
        out_fmt = "png"

    fmt_def = FORMAT_MAP[out_fmt]
    base = sanitize_base_name(original_name)
    output_name = f"{base}_studio.{fmt_def['extension']}"
    output_path = out_dir / output_name
    quality = max(20, min(100, int(edit.get("quality", 90))))

    if out_fmt == "png":
        img.save(output_path, format="PNG", compress_level=6, optimize=True)
    elif out_fmt == "webp":
        img.save(output_path, format="WEBP", quality=quality, method=4)
    elif out_fmt == "avif":
        img.save(output_path, format="AVIF", quality=quality, speed=6)
    elif out_fmt == "jpeg":
        flatten_alpha(img, "#FFFFFF").save(output_path, format="JPEG", quality=quality, progressive=True, optimize=True)

    duration_ms = max(1, int((time.perf_counter() - started) * 1000))

    aspect_map = {
        "1:1": 1.0,
        "4:5": 4.0 / 5.0,
        "16:9": 16.0 / 9.0,
        "9:16": 9.0 / 16.0,
        "4:3": 4.0 / 3.0,
        "3:2": 3.0 / 2.0,
        "2:1": 2.0,
    }
    aspect_key = str(edit.get("aspect", "original"))
    exp_ratio = aspect_map.get(aspect_key) if border_px == 0 else None
    bg_rep = str(edit.get("bgReplace", "transparent"))
    exp_bg = bg_rep if (edit.get("removeBg") and bg_rep != "transparent" and border_px == 0 and corner_radius == 0) else ""

    studio_contract: Dict[str, Any] = {
        "mode": "studio",
        "expectedFormat": out_fmt,
        "expectedWidth": img.width,
        "expectedHeight": img.height,
        "expectedAspectRatio": exp_ratio,
        "expectedAspectLabel": aspect_key if exp_ratio else "",
        "expectedAlpha": bool(needs_alpha and out_fmt in ("png", "webp", "avif")),
        "expectedBgColor": exp_bg,
        "stripMetadata": True,
    }

    def _remediate_studio(v: Dict[str, Any]) -> bool:
        failed_keys = {c["key"] for c in v["checks"] if not c["passed"]}
        if "privacy" not in failed_keys:
            return False
        if out_fmt == "png":
            img.save(output_path, format="PNG", compress_level=6, optimize=True)
            return True
        if out_fmt == "jpeg":
            flatten_alpha(img, "#FFFFFF").save(output_path, format="JPEG", quality=quality, progressive=True, optimize=True)
            return True
        return False

    verification = enforce_quality_gate(output_path, studio_contract, remediate_fn=_remediate_studio)
    size_bytes = os.path.getsize(output_path)

    return {
        "conversionId": conversion_id,
        "outputName": output_name,
        "outputPath": str(output_path),
        "previewPath": str(output_path),
        "format": out_fmt,
        "mimeType": fmt_def["mimeType"],
        "size": size_bytes,
        "width": img.width,
        "height": img.height,
        "durationMs": duration_ms,
        "sha256": verification["sha256"],
        "verification": verification,
        "downloadUrl": f"/api/outputs/{conversion_id}/download",
        "previewUrl": f"/api/outputs/{conversion_id}/preview",
    }


def process_batch_compose(
    source_entries: List[Tuple[Path, str]],
    mode: str,
    options: Dict[str, Any],
    outputs_root: Path,
) -> Dict[str, Any]:
    """Multi-image utilities: Merge to Multi-Page PDF, Animated GIF Maker, Grid/Strip Collage."""
    if len(source_entries) < 2:
        raise ValueError("Please upload at least 2 images to combine.")

    started = time.perf_counter()
    conversion_id = str(uuid.uuid4())
    out_dir = outputs_root / conversion_id
    out_dir.mkdir(parents=True, exist_ok=True)

    loaded: List[Image.Image] = []
    for sp, _ in source_entries[:24]:
        im, _ = open_any_image(sp, out_dir, load_pixels=False)
        if max(im.width, im.height) > 2400:
            if im.format == "JPEG":
                im.draft("RGB", (2400, 2400))
            im.load()
            im.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
        else:
            im.load()
        loaded.append(ImageOps.exif_transpose(im))

    if mode == "merge-pdf":
        pages = [flatten_alpha(im, "#FFFFFF") for im in loaded]
        output_name = f"VisaPassportImage-Merged-{len(pages)}-Pages.pdf"
        output_path = out_dir / output_name
        dpi = int(options.get("dpi", 150))
        pages[0].save(
            output_path,
            format="PDF",
            save_all=True,
            append_images=pages[1:],
            resolution=float(dpi),
            quality=88,
        )
        preview_path = out_dir / "preview.png"
        pages[0].save(preview_path, format="PNG", compress_level=4)
        out_w, out_h = pages[0].width, pages[0].height
        fmt, mime = "pdf", "application/pdf"

    elif mode == "animated-gif":
        fps = max(1, min(15, int(options.get("fps", 2))))
        duration_ms = int(round(1000 / fps))
        target_w = min(800, max(240, min(im.width for im in loaded)))
        target_h = min(800, max(240, min(im.height for im in loaded)))
        frames = [
            ImageOps.fit(flatten_alpha(im, "#FFFFFF"), (target_w, target_h), method=Image.Resampling.LANCZOS)
            .quantize(colors=256, method=Image.Quantize.MEDIANCUT)
            for im in loaded
        ]
        output_name = f"VisaPassportImage-Animation-{len(frames)}f.gif"
        output_path = out_dir / output_name
        frames[0].save(
            output_path,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=duration_ms,
            loop=0,
            optimize=True,
        )
        preview_path = output_path
        out_w, out_h = target_w, target_h
        fmt, mime = "gif", "image/gif"

    elif mode == "collage":
        layout = str(options.get("layout", "grid"))  # grid | horizontal | vertical
        gap = 20
        pad = 24
        cell = 640
        bg_rgb = hex_to_rgb(str(options.get("backgroundColor", "#FFFFFF")))
        n = len(loaded)

        if layout == "horizontal":
            cols, rows = n, 1
        elif layout == "vertical":
            cols, rows = 1, n
        else:
            cols = 2 if n <= 4 else 3
            rows = math.ceil(n / cols)

        cw = pad * 2 + cols * cell + (cols - 1) * gap
        ch = pad * 2 + rows * cell + (rows - 1) * gap
        canvas = Image.new("RGB", (cw, ch), bg_rgb)

        for idx, im in enumerate(loaded):
            r = idx // cols
            c = idx % cols
            tile = ImageOps.fit(flatten_alpha(im, "#FFFFFF"), (cell, cell), method=Image.Resampling.LANCZOS)
            x = pad + c * (cell + gap)
            y = pad + r * (cell + gap)
            canvas.paste(tile, (x, y))

        output_name = f"VisaPassportImage-Collage-{layout}-{n}.jpg"
        output_path = out_dir / output_name
        canvas.save(output_path, format="JPEG", quality=92, progressive=True, optimize=True)
        preview_path = output_path
        out_w, out_h = cw, ch
        fmt, mime = "jpeg", "image/jpeg"

    else:
        raise ValueError(f"Unsupported compose mode: {mode}")

    compose_count = len(loaded)
    for im in loaded:
        im.close()

    verification = enforce_quality_gate(
        output_path,
        {
            "mode": "compose",
            "expectedFormat": fmt,
            "expectedWidth": out_w if fmt != "pdf" else None,
            "expectedHeight": out_h if fmt != "pdf" else None,
            "expectedPages": compose_count if mode == "merge-pdf" else 0,
            "expectedFrames": compose_count if mode == "animated-gif" else 0,
            "stripMetadata": True,
        },
    )

    return {
        "conversionId": conversion_id,
        "outputName": output_name,
        "outputPath": str(output_path),
        "previewPath": str(preview_path),
        "format": fmt,
        "mimeType": mime,
        "size": os.path.getsize(output_path),
        "width": out_w,
        "height": out_h,
        "count": len(source_entries),
        "mode": mode,
        "durationMs": max(1, int((time.perf_counter() - started) * 1000)),
        "sha256": verification["sha256"],
        "verification": verification,
        "downloadUrl": f"/api/outputs/{conversion_id}/download",
        "previewUrl": f"/api/outputs/{conversion_id}/preview",
    }
