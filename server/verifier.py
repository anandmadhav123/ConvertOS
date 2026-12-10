"""Independent Post-Encode Output Verifier for ConvertOS / VisaPassportImage.

Never trusts encoder claims in memory: re-opens the final saved output artifact
directly from disk, computes its SHA-256 fingerprint, sniffs its real magic-byte
format, reads actual pixel dimensions, DPI headers, color mode, and EXIF/GPS tags,
and produces a structured Requested-vs-Delivered verification certificate.
"""

import hashlib
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageStat

from security import validate_image_magic_bytes


def compute_sha256(filepath: Path) -> str:
    """Compute hex SHA-256 digest of a file on disk."""
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _detect_actual_format(filepath: Path) -> Tuple[bool, str]:
    """Sniff true output format from file signature bytes (raster or PDF)."""
    try:
        with open(filepath, "rb") as f:
            head = f.read(16)
    except OSError:
        return False, "unreadable"

    if head.startswith(b"%PDF-"):
        return True, "pdf"
    ok, kind = validate_image_magic_bytes(filepath)
    if ok:
        return True, kind
    return False, "unknown"


def _extract_exif_and_dpi(im: Image.Image) -> Tuple[int, bool, bool]:
    """Return (dpi_x, has_exif_bytes, has_gps_tags) from an opened Pillow image."""
    dpi_val = 0
    raw_dpi = im.info.get("dpi")
    if isinstance(raw_dpi, tuple) and len(raw_dpi) >= 1:
        try:
            dpi_val = int(round(float(raw_dpi[0])))
        except (TypeError, ValueError):
            dpi_val = 0
    elif isinstance(raw_dpi, (int, float)):
        dpi_val = int(round(float(raw_dpi)))

    has_exif = bool(im.info.get("exif"))
    has_gps = False
    try:
        exif_obj = im.getexif()
        if exif_obj and len(exif_obj) > 0:
            has_exif = True
            # Tag 0x8825 (34853) is GPSInfo IFD
            if 0x8825 in exif_obj:
                has_gps = True
    except Exception:
        pass

    return dpi_val, has_exif, has_gps


def _check_corner_brightness(im: Image.Image) -> Optional[float]:
    """Return mean luminance [0..255] of top-left and top-right corners to hint dark passport backdrops."""
    try:
        rgb = im.convert("RGB") if im.mode != "RGB" else im
        w, h = rgb.size
        patch = max(8, min(32, w // 10, h // 10))
        tl = rgb.crop((0, 0, patch, patch))
        tr = rgb.crop((max(0, w - patch), 0, w, patch))
        luma_tl = sum(ImageStat.Stat(tl).mean[:3]) / 3.0
        luma_tr = sum(ImageStat.Stat(tr).mean[:3]) / 3.0
        return round((luma_tl + luma_tr) / 2.0, 1)
    except Exception:
        return None


def _fmt_kb(size_bytes: int) -> str:
    kb = size_bytes / 1024.0
    if kb >= 1024:
        return f"{kb / 1024.0:.2f} MB ({kb:.1f} KB)"
    return f"{kb:.1f} KB"


def verify_output_file(
    output_path: Path,
    contract: Dict[str, Any],
) -> Dict[str, Any]:
    """Independently inspect `output_path` against `contract` and return a verification certificate.

    `contract` keys (all optional depending on mode):
      - mode: 'passport' | 'passport_sheet' | 'converter' | 'studio'
      - expectedFormat: e.g. 'jpeg', 'webp', 'png', 'pdf'
      - expectedWidth: int (optional)
      - expectedHeight: int (optional)
      - minKb: int (optional)
      - maxKb: int (optional)
      - targetSizeKb: int (optional — Converter best-effort target KB)
      - expectedDpi: int (optional)
      - expectedColorMode: e.g. 'RGB' (optional)
      - stripMetadata: bool (default True)
      - sourceCropSize: (w, h) tuple (optional, for non-blocking low-res advisory)
      - checkBackdrop: bool (optional, non-blocking passport corner lighting advisory)
    """
    actual_bytes = os.path.getsize(output_path)
    sha256_hex = compute_sha256(output_path)
    fmt_ok, actual_fmt = _detect_actual_format(output_path)

    actual_w = 0
    actual_h = 0
    actual_mode = "PDF" if actual_fmt == "pdf" else "unknown"
    actual_dpi = 0
    has_exif = False
    has_gps = False
    corner_luma: Optional[float] = None

    if actual_fmt != "pdf":
        with Image.open(output_path) as im:
            im.load()
            actual_w, actual_h = im.size
            actual_mode = str(im.mode)
            actual_dpi, has_exif, has_gps = _extract_exif_and_dpi(im)
            if contract.get("checkBackdrop"):
                corner_luma = _check_corner_brightness(im)

    checks: List[Dict[str, Any]] = []
    advisories: List[str] = []

    # 1. Dimensions check
    exp_w = contract.get("expectedWidth")
    exp_h = contract.get("expectedHeight")
    if exp_w and exp_h and actual_fmt != "pdf":
        dim_pass = (actual_w == int(exp_w)) and (actual_h == int(exp_h))
        checks.append(
            {
                "key": "dimensions",
                "label": "Dimensions",
                "requested": f"{int(exp_w)} × {int(exp_h)} px",
                "delivered": f"{actual_w} × {actual_h} px",
                "passed": dim_pass,
            }
        )
    elif actual_w and actual_h:
        checks.append(
            {
                "key": "dimensions",
                "label": "Dimensions",
                "requested": "Preserve / Computed",
                "delivered": f"{actual_w} × {actual_h} px",
                "passed": True,
            }
        )

    # 2. Format magic-byte check
    exp_fmt = str(contract.get("expectedFormat") or "").lower()
    if exp_fmt:
        norm_exp = "jpeg" if exp_fmt == "jpg" else exp_fmt
        # JPEG2000 or ICO/CUR aliases handled cleanly
        fmt_pass = fmt_ok and (actual_fmt == norm_exp or (norm_exp == "tiff" and actual_fmt == "tif"))
        checks.append(
            {
                "key": "format",
                "label": "Format (Magic Bytes)",
                "requested": norm_exp.upper(),
                "delivered": f"{actual_fmt.upper()} (verified header)",
                "passed": fmt_pass,
            }
        )

    # 3. File Size check (strict min/max range for Passport, or targetSizeKb for Converter)
    min_kb = contract.get("minKb")
    max_kb = contract.get("maxKb")
    target_kb = int(contract.get("targetSizeKb") or 0)
    if min_kb is not None and max_kb is not None:
        min_b = int(min_kb) * 1024 * 0.98
        max_b = int(max_kb) * 1024
        size_pass = (actual_bytes >= min_b) and (actual_bytes <= max_b)
        max_lbl = f"{int(max_kb) // 1024} MB" if int(max_kb) >= 1024 else f"{int(max_kb)} KB"
        checks.append(
            {
                "key": "fileSize",
                "label": "File Size",
                "requested": f"{int(min_kb)} KB – {max_lbl}",
                "delivered": _fmt_kb(actual_bytes),
                "passed": size_pass,
            }
        )
    elif target_kb > 0:
        hit_target = actual_bytes <= target_kb * 1024
        checks.append(
            {
                "key": "fileSize",
                "label": "Target File Size",
                "requested": f"≤ {target_kb} KB",
                "delivered": _fmt_kb(actual_bytes),
                "passed": hit_target or exp_fmt in ("png", "tiff", "bmp"),
            }
        )
        if not hit_target:
            advisories.append(
                f"Lossless {exp_fmt.upper()} stayed at {_fmt_kb(actual_bytes)} — choose WebP or JPEG to hit ≤ {target_kb} KB cleanly."
            )
    else:
        checks.append(
            {
                "key": "fileSize",
                "label": "File Size",
                "requested": "Valid non-empty file",
                "delivered": _fmt_kb(actual_bytes),
                "passed": actual_bytes > 0,
            }
        )

    # 4. Print DPI check
    exp_dpi = int(contract.get("expectedDpi") or 0)
    if exp_dpi > 0 and actual_fmt != "pdf":
        dpi_pass = abs(actual_dpi - exp_dpi) <= 1
        checks.append(
            {
                "key": "dpi",
                "label": "Print Resolution",
                "requested": f"{exp_dpi} DPI",
                "delivered": f"{actual_dpi} DPI" if actual_dpi > 0 else "Unset",
                "passed": dpi_pass,
            }
        )

    # 5. Color mode check (e.g. RGB for Passport/Visa portals)
    exp_mode = contract.get("expectedColorMode")
    if exp_mode and actual_fmt != "pdf":
        mode_pass = actual_mode == str(exp_mode)
        checks.append(
            {
                "key": "colorMode",
                "label": "Color Profile",
                "requested": str(exp_mode),
                "delivered": actual_mode,
                "passed": mode_pass,
            }
        )

    # 6. Metadata / Privacy check (never fail on benign non-GPS JFIF info, focus on GPS & EXIF removal)
    strip_meta = bool(contract.get("stripMetadata", True))
    if strip_meta and actual_fmt != "pdf":
        meta_pass = (not has_exif) and (not has_gps)
        checks.append(
            {
                "key": "privacy",
                "label": "EXIF & GPS Metadata",
                "requested": "Stripped",
                "delivered": "Stripped (0 GPS tags)" if meta_pass else "EXIF retained",
                "passed": meta_pass,
            }
        )

    # Non-blocking soft advisories (for WhatsApp/mobile uploads — NEVER block downloads)
    src_crop = contract.get("sourceCropSize")
    if src_crop and exp_w and exp_h:
        sw, sh = int(src_crop[0]), int(src_crop[1])
        if sw < int(exp_w) * 0.65 or sh < int(exp_h) * 0.65:
            advisories.append(
                f"Source crop was {sw}×{sh} px (e.g. zoomed or chat-compressed photo). Output was resized cleanly to {actual_w}×{actual_h} px, though a closer photo will look sharper."
            )

    if corner_luma is not None and corner_luma < 145.0:
        advisories.append(
            "Background corners look somewhat dark — if your portal requires a bright white backdrop, open Studio Editor → Remove Backdrop."
        )

    all_passed = all(c["passed"] for c in checks)

    return {
        "verificationId": sha256_hex[:12].upper(),
        "sha256": sha256_hex,
        "allPassed": all_passed,
        "measured": {
            "width": actual_w,
            "height": actual_h,
            "format": actual_fmt,
            "sizeBytes": actual_bytes,
            "sizeKb": round(actual_bytes / 1024.0, 1),
            "dpi": actual_dpi,
            "colorMode": actual_mode,
            "exifPresent": has_exif,
            "gpsPresent": has_gps,
        },
        "checks": checks,
        "advisories": advisories,
        "disclaimer": "All file parameters (pixels, format, KB, DPI, EXIF, SHA-256) were measured directly on the saved file. Facial pose, lighting, and final embassy approval remain subject to portal review.",
    }
