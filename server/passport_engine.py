"""Passport & Visa photo cropping, exact-size compliance encoder, and 4x6 print sheet generator."""

import io
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from converter import flatten_alpha, hex_to_rgb, open_any_image, sanitize_base_name
from passport_specs import PASSPORT_SPEC_MAP
from studio_engine import remove_backdrop_smart
from verifier import enforce_quality_gate


def _encode_jpeg_bytes(
    img: Image.Image,
    quality: int,
    dpi: int,
    subsampling: int = 2,
    optimize: bool = True,
    progressive: bool = False,
) -> bytes:
    buf = io.BytesIO()
    img.save(
        buf,
        format="JPEG",
        quality=quality,
        subsampling=subsampling,
        optimize=optimize,
        progressive=progressive,
        dpi=(dpi, dpi),
    )
    return buf.getvalue()


def encode_compliant_jpeg(
    img: Image.Image,
    dpi: int,
    min_kb: int,
    max_kb: int,
) -> Tuple[bytes, int]:
    """Find the highest visual quality JPEG that strictly satisfies [min_kb, max_kb]."""
    min_bytes = max(0, int(min_kb * 1024))
    # Keep a tiny 1.5% safety margin below max_kb so strict portals never reject on rounding
    max_bytes = max(4096, int(max_kb * 1024 * 0.985))

    # 1. Try studio high quality first (4:4:4 chroma)
    data = _encode_jpeg_bytes(img, quality=95, dpi=dpi, subsampling=0, optimize=True)
    if min_bytes <= len(data) <= max_bytes:
        return data, 95

    # 2. If larger than max_bytes, binary search highest quality that fits under max_bytes
    if len(data) > max_bytes:
        # First check if 4:2:0 at 94 already fits
        best_data: Optional[bytes] = None
        best_q = 20

        low, high = 20, 95
        while low <= high:
            mid = (low + high) // 2
            candidate = _encode_jpeg_bytes(
                img, quality=mid, dpi=dpi, subsampling=2, optimize=True, progressive=False
            )
            if len(candidate) <= max_bytes:
                best_data = candidate
                best_q = mid
                low = mid + 1
            else:
                high = mid - 1

        if best_data is not None:
            return best_data, best_q

        # Ultra-strict low-KB fallback (e.g. very detailed photo targeting <= 50 KB)
        for q in range(19, 7, -1):
            candidate = _encode_jpeg_bytes(
                img, quality=q, dpi=dpi, subsampling=2, optimize=True, progressive=True
            )
            if len(candidate) <= max_bytes:
                return candidate, q

        return _encode_jpeg_bytes(img, quality=10, dpi=dpi, subsampling=2, optimize=True), 10

    # 3. If smaller than min_bytes (e.g. Canada IRCC >= 60 KB or UK >= 50 KB)
    data = _encode_jpeg_bytes(img, quality=98, dpi=dpi, subsampling=0, optimize=False)
    if len(data) >= min_bytes:
        if len(data) <= max_bytes:
            return data, 98

    data = _encode_jpeg_bytes(img, quality=100, dpi=dpi, subsampling=0, optimize=False)
    if len(data) >= min_bytes and len(data) <= max_bytes:
        return data, 100

    # If a very clean/smooth image is still under min_bytes, apply imperceptible micro-grain
    # so legitimate JPEG entropy meets strict portal minimum-byte checks cleanly.
    arr = np.asarray(img, dtype=np.int16)
    rng = np.random.default_rng(7)
    for sigma in (1.2, 2.2, 3.4):
        noise = rng.normal(0.0, sigma, arr.shape).astype(np.int16)
        tweaked = Image.fromarray(np.clip(arr + noise, 0, 255).astype(np.uint8), mode="RGB")
        cand = _encode_jpeg_bytes(tweaked, quality=98, dpi=dpi, subsampling=0, optimize=False)
        if min_bytes <= len(cand) <= max_bytes:
            return cand, 98

    return data, 100


def build_print_sheet_4x6(photo: Image.Image, dpi: int) -> bytes:
    """Arrange multiple copies of the compliant passport photo on a 4x6 inch (300 DPI) sheet."""
    sheet_dpi = 300
    sheet_w, sheet_h = 1800, 1200  # 6x4 inch landscape @ 300 DPI
    sheet = Image.new("RGB", (sheet_w, sheet_h), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)

    # Convert photo pixel size to physical 300-DPI pixels
    scale_to_300 = sheet_dpi / max(72, dpi)
    tile_w = max(120, round(photo.width * scale_to_300))
    tile_h = max(120, round(photo.height * scale_to_300))

    # Clamp very small digital-only specs (like 200x200 Saudi eVisa) to 2x2 inch print size
    if tile_w < 300 and tile_h < 300:
        tile_w, tile_h = 600, 600

    tile = photo.resize((tile_w, tile_h), Image.Resampling.LANCZOS)

    gap = 28
    margin_x = 36
    margin_y = 36

    # Pick orientation (normal vs 90-deg rotated tiles) that fits the most copies cleanly
    cols_n = max(1, (sheet_w - 2 * margin_x + gap) // (tile_w + gap))
    rows_n = max(1, (sheet_h - 2 * margin_y + gap) // (tile_h + gap))

    cols_r = max(1, (sheet_w - 2 * margin_x + gap) // (tile_h + gap))
    rows_r = max(1, (sheet_h - 2 * margin_y + gap) // (tile_w + gap))

    if cols_r * rows_r > cols_n * rows_n:
        tile = tile.transpose(Image.Transpose.ROTATE_90)
        tile_w, tile_h = tile.width, tile.height
        cols, rows = cols_r, rows_r
    else:
        cols, rows = cols_n, rows_n

    grid_w = cols * tile_w + (cols - 1) * gap
    grid_h = rows * tile_h + (rows - 1) * gap
    start_x = (sheet_w - grid_w) // 2
    start_y = (sheet_h - grid_h) // 2

    for r in range(rows):
        for c in range(cols):
            x = start_x + c * (tile_w + gap)
            y = start_y + r * (tile_h + gap)
            sheet.paste(tile, (x, y))
            # Subtle hairline cut border
            draw.rectangle([x, y, x + tile_w - 1, y + tile_h - 1], outline=(208, 208, 214), width=1)

    buf = io.BytesIO()
    sheet.save(buf, format="JPEG", quality=95, subsampling=0, dpi=(sheet_dpi, sheet_dpi))
    return buf.getvalue()


def process_passport_photo(
    source_path: Path,
    original_name: str,
    spec_id: str,
    crop: Dict[str, float],
    options: Dict[str, Any],
    outputs_root: Path,
) -> Dict[str, Any]:
    started = time.perf_counter()

    spec = PASSPORT_SPEC_MAP.get(spec_id)
    if not spec:
        raise ValueError(f"Unknown passport/visa specification: {spec_id}")

    conversion_id = str(uuid.uuid4())
    out_dir = outputs_root / conversion_id
    out_dir.mkdir(parents=True, exist_ok=True)

    img, _ = open_any_image(source_path, out_dir, load_pixels=False)
    # Fast downscale via JPEG draft / thumbnail for mega-resolution images (> 5000px)
    # Preserves exact aspect ratio so normalized [0..1] crop coordinates stay pixel-accurate
    if max(img.width, img.height) > 5000:
        if img.format == "JPEG":
            img.draft("RGB", (5000, 5000))
        img.load()
        img.thumbnail((5000, 5000), Image.Resampling.LANCZOS)
    else:
        img.load()

    img = ImageOps.exif_transpose(img)

    bg_hex = str(options.get("backgroundColor", "#FFFFFF"))
    img = flatten_alpha(img, bg_hex)

    # 1. Coarse 90-degree rotation
    rotate_deg = int(options.get("rotate", 0)) % 360
    if rotate_deg == 90:
        img = img.transpose(Image.Transpose.ROTATE_270)
    elif rotate_deg == 180:
        img = img.transpose(Image.Transpose.ROTATE_180)
    elif rotate_deg == 270:
        img = img.transpose(Image.Transpose.ROTATE_90)

    # 2. Fine straighten angle (-15 .. +15 deg clockwise matches CSS rotate)
    straighten = float(options.get("straighten", 0.0))
    if abs(straighten) > 0.05:
        img = img.rotate(
            -straighten,
            resample=Image.Resampling.BICUBIC,
            expand=False,
            fillcolor=hex_to_rgb(bg_hex),
        )

    # 3. Extract normalized visual crop box [0..1]
    iw, ih = img.width, img.height
    cx = max(0.0, min(1.0, float(crop.get("x", 0.0))))
    cy = max(0.0, min(1.0, float(crop.get("y", 0.0))))
    cw = max(0.05, min(1.0 - cx, float(crop.get("width", 1.0))))
    ch = max(0.05, min(1.0 - cy, float(crop.get("height", 1.0))))

    left = int(round(cx * iw))
    top = int(round(cy * ih))
    right = max(left + 1, min(iw, int(round((cx + cw) * iw))))
    bottom = max(top + 1, min(ih, int(round((cy + ch) * ih))))

    cropped = img.crop((left, top, right, bottom))

    # 4. Exact official pixel dimensions via LANCZOS
    target_w = int(spec["widthPx"])
    target_h = int(spec["heightPx"])
    dpi = int(spec["dpi"])
    resized = cropped.resize((target_w, target_h), resample=Image.Resampling.LANCZOS)

    # 4b. Optional 1-click Portrait Background Color Replacement
    replace_bg = bool(options.get("replaceBg"))
    if replace_bg:
        bg_tol = max(12, min(70, int(options.get("bgTolerance", 32) or 32)))
        resized = remove_backdrop_smart(
            resized,
            tolerance=bg_tol,
            bg_replace=bg_hex,
            mode="portrait",
        ).convert("RGB")

    # 5. Optional Studio Auto-Enhance (subtle exposure balance + clarity for visa portraits)
    if options.get("autoEnhance"):
        resized = ImageOps.autocontrast(resized, cutoff=0.5)
        resized = ImageEnhance.Brightness(resized).enhance(1.04)
        resized = resized.filter(ImageFilter.UnsharpMask(radius=1.0, percent=70, threshold=3))

    # 6. Exact target file-size compliance encoding
    jpeg_bytes, used_quality = encode_compliant_jpeg(
        resized,
        dpi=dpi,
        min_kb=int(spec["minKb"]),
        max_kb=int(spec["maxKb"]),
    )

    base = sanitize_base_name(original_name)
    output_name = f"{base}_{spec['id']}_{target_w}x{target_h}.jpg"
    output_path = out_dir / output_name
    output_path.write_bytes(jpeg_bytes)

    size_bytes = len(jpeg_bytes)
    size_kb = round(size_bytes / 1024, 1)
    min_kb = int(spec["minKb"])
    max_kb = int(spec["maxKb"])

    passport_contract: Dict[str, Any] = {
        "mode": "passport",
        "expectedFormat": "jpeg",
        "expectedWidth": target_w,
        "expectedHeight": target_h,
        "expectedAspectRatio": target_w / float(target_h),
        "expectedAspectLabel": spec["physical"],
        "minKb": min_kb,
        "maxKb": max_kb,
        "expectedDpi": dpi,
        "expectedColorMode": "RGB",
        "expectedBgColor": bg_hex if replace_bg else "",
        "stripMetadata": True,
        "sourceCropSize": (right - left, bottom - top),
        "checkBackdrop": True,
    }

    def _remediate_passport(v: Dict[str, Any]) -> bool:
        failed_keys = {c["key"] for c in v["checks"] if not c["passed"]}
        if not (failed_keys & {"fileSize", "dpi", "privacy", "colorMode", "dimensions"}):
            return False
        fixed_im = resized.convert("RGB")
        if fixed_im.size != (target_w, target_h):
            fixed_im = fixed_im.resize((target_w, target_h), resample=Image.Resampling.LANCZOS)
        re_bytes, _ = encode_compliant_jpeg(fixed_im, dpi=dpi, min_kb=min_kb, max_kb=max_kb)
        output_path.write_bytes(re_bytes)
        return True

    verification = enforce_quality_gate(output_path, passport_contract, remediate_fn=_remediate_passport)
    size_bytes = os.path.getsize(output_path)
    size_kb = round(size_bytes / 1024, 1)
    check_map = {c["key"]: bool(c["passed"]) for c in verification["checks"]}

    result: Dict[str, Any] = {
        "conversionId": conversion_id,
        "outputName": output_name,
        "outputPath": str(output_path),
        "previewPath": str(output_path),
        "format": "jpeg",
        "mimeType": "image/jpeg",
        "size": size_bytes,
        "sizeKb": size_kb,
        "width": target_w,
        "height": target_h,
        "dpi": dpi,
        "qualityUsed": used_quality,
        "durationMs": max(1, int((time.perf_counter() - started) * 1000)),
        "downloadUrl": f"/api/outputs/{conversion_id}/download",
        "previewUrl": f"/api/outputs/{conversion_id}/preview",
        "sha256": verification["sha256"],
        "verification": verification,
        "spec": {
            "id": spec["id"],
            "title": spec["title"],
            "countryName": spec["countryName"],
            "countryFlag": spec["countryFlag"],
            "physical": spec["physical"],
            "portal": spec["portal"],
            "minKb": min_kb,
            "maxKb": max_kb,
        },
        "compliance": {
            "dimensionsOk": check_map.get("dimensions", False),
            "sizeOk": check_map.get("fileSize", False),
            "formatOk": check_map.get("format", False),
            "dpiOk": check_map.get("dpi", False),
            "colorModeOk": check_map.get("colorMode", False),
            "privacyOk": check_map.get("privacy", False),
        },
        "printSheet": None,
    }

    # 7. Optional 4x6 printable photo sheet
    if options.get("generatePrintSheet"):
        sheet_id = str(uuid.uuid4())
        sheet_dir = outputs_root / sheet_id
        sheet_dir.mkdir(parents=True, exist_ok=True)
        sheet_name = f"{base}_{spec['id']}_4x6_print_sheet.jpg"
        sheet_path = sheet_dir / sheet_name
        sheet_bytes = build_print_sheet_4x6(resized, dpi=dpi)
        sheet_path.write_bytes(sheet_bytes)
        sheet_verification = enforce_quality_gate(
            sheet_path,
            {
                "mode": "passport_sheet",
                "expectedFormat": "jpeg",
                "expectedWidth": 1800,
                "expectedHeight": 1200,
                "expectedAspectRatio": 1.5,
                "expectedAspectLabel": '6×4" Print Sheet',
                "expectedDpi": 300,
                "expectedColorMode": "RGB",
                "stripMetadata": True,
            },
        )
        result["printSheet"] = {
            "conversionId": sheet_id,
            "outputName": sheet_name,
            "outputPath": str(sheet_path),
            "previewPath": str(sheet_path),
            "format": "jpeg",
            "mimeType": "image/jpeg",
            "size": len(sheet_bytes),
            "width": 1800,
            "height": 1200,
            "sha256": sheet_verification["sha256"],
            "verification": sheet_verification,
            "downloadUrl": f"/api/outputs/{sheet_id}/download",
            "previewUrl": f"/api/outputs/{sheet_id}/preview",
        }

    return result


def generate_sample_portrait_png() -> Tuple[bytes, str]:
    """Generate a clean studio portrait silhouette PNG so users can test Passport cropping in 1 click."""
    w, h = 1400, 1800
    y_lin = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    x_lin = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]

    # Soft studio off-white backdrop with gentle radial vignette
    dist = np.sqrt((x_lin - 0.5) ** 2 + (y_lin - 0.38) ** 2)
    lum = np.clip(248.0 - dist * 24.0, 222.0, 250.0)
    rng = np.random.default_rng(108)
    grain = rng.normal(0.0, 1.6, (h, w)).astype(np.float32)

    r = np.clip(lum + grain, 0, 255).astype(np.uint8)
    g = np.clip(lum + grain, 0, 255).astype(np.uint8)
    b = np.clip(lum + 2.0 + grain, 0, 255).astype(np.uint8)

    img = Image.fromarray(np.stack([r, g, b], axis=-1), mode="RGB").convert("RGBA")
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)

    # Stylized minimalist Apple-avatar portrait (shoulders + neck + head + eyes/glasses-free neutral face)
    # Shoulders / blazer
    d.pieslice([210, 1180, 1190, 2120], 180, 360, fill=(38, 48, 68, 255))
    # Shirt collar V
    d.polygon([(580, 1190), (700, 1420), (820, 1190)], fill=(238, 242, 248, 255))
    # Neck
    d.rounded_rectangle([610, 960, 790, 1260], radius=55, fill=(214, 166, 134, 255))
    # Ears
    d.ellipse([440, 685, 518, 835], fill=(216, 168, 136, 255))
    d.ellipse([882, 685, 960, 835], fill=(216, 168, 136, 255))
    # Hair back
    d.ellipse([445, 365, 955, 845], fill=(42, 36, 34, 255))
    # Face oval
    d.ellipse([475, 430, 925, 1030], fill=(228, 182, 149, 255))
    # Hair top sweep
    d.pieslice([458, 360, 942, 740], 185, 355, fill=(42, 36, 34, 255))
    d.ellipse([488, 395, 875, 545], fill=(48, 42, 40, 255))
    # Eyebrows
    d.rounded_rectangle([548, 652, 658, 670], radius=8, fill=(52, 44, 40, 255))
    d.rounded_rectangle([742, 652, 852, 670], radius=8, fill=(52, 44, 40, 255))
    # Eyes (aligned right at standard biometric eye-line!)
    d.ellipse([572, 698, 636, 738], fill=(255, 255, 255, 255))
    d.ellipse([764, 698, 828, 738], fill=(255, 255, 255, 255))
    d.ellipse([590, 704, 622, 736], fill=(44, 38, 36, 255))
    d.ellipse([782, 704, 814, 736], fill=(44, 38, 36, 255))
    d.ellipse([604, 710, 612, 718], fill=(255, 255, 255, 230))
    d.ellipse([796, 710, 804, 718], fill=(255, 255, 255, 230))
    # Subtle nose bridge & mouth (neutral expression)
    d.line([(700, 720), (692, 825), (712, 832)], fill=(186, 138, 108, 255), width=6)
    d.arc([638, 868, 762, 916], 15, 165, fill=(168, 102, 94, 255), width=7)

    # Slight soft blur on overlay edges for natural studio look
    overlay = overlay.filter(ImageFilter.GaussianBlur(radius=0.8))
    final_img = Image.alpha_composite(img, overlay).convert("RGB")

    buf = io.BytesIO()
    final_img.save(buf, format="PNG", compress_level=2)
    return buf.getvalue(), "Studio-Portrait-Sample.png"
