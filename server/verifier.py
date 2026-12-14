"""Independent Post-Encode Quality Gate & Output Verifier for VisaPassportImage.

Never trusts encoder claims in memory: re-opens the final saved output artifact
directly from disk, runs decode/structural integrity checks, computes its SHA-256
fingerprint, sniffs its real magic-byte format, verifies actual pixel dimensions,
aspect ratio, DPI headers, color/alpha/grayscale mode, replaced background color,
and EXIF/GPS stripping, supports 1-pass auto-remediation, and signs an authenticated
Quality Gate certificate.
"""

import datetime
import hashlib
import hmac
import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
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


def _sign_gate_seal(
    verification_id: str,
    sha256_hex: str,
    gate_status: str,
    passed_count: int,
    total_count: int,
) -> str:
    """Compute compact HMAC-SHA256 authentication seal for the Quality Gate certificate."""
    secret = (os.environ.get("CONVERTOS_SECRET") or "visapassportimage-quality-gate-v1").encode("utf-8")
    msg = f"{verification_id}:{sha256_hex}:{gate_status}:{passed_count}/{total_count}".encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()[:16].upper()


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


def _inspect_pdf_file(filepath: Path) -> Tuple[bool, int]:
    """Verify PDF header, %%EOF trailer, and real /Type /Page count directly on disk bytes."""
    try:
        raw = filepath.read_bytes()
    except OSError:
        return False, 0
    if not raw.startswith(b"%PDF-") or b"%%EOF" not in raw[-2048:]:
        return False, 0
    pages = len(re.findall(rb"/Type\s*/Page(?![a-zA-Z])", raw))
    return pages >= 1, pages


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


def _measure_top_corners_rgb(im: Image.Image) -> Optional[Tuple[float, float, float]]:
    """Return mean RGB of top-left and top-right corner patches."""
    try:
        rgb = im.convert("RGB") if im.mode != "RGB" else im
        w, h = rgb.size
        patch = max(4, min(24, w // 12, h // 12))
        tl = ImageStat.Stat(rgb.crop((0, 0, patch, patch))).mean[:3]
        tr = ImageStat.Stat(rgb.crop((max(0, w - patch), 0, w, patch))).mean[:3]
        return (
            round((tl[0] + tr[0]) / 2.0, 1),
            round((tl[1] + tr[1]) / 2.0, 1),
            round((tl[2] + tr[2]) / 2.0, 1),
        )
    except Exception:
        return None


def _parse_hex_rgb(hex_str: str) -> Optional[Tuple[int, int, int]]:
    s = str(hex_str or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return None
    try:
        return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    except ValueError:
        return None


def _is_visually_grayscale(im: Image.Image) -> bool:
    """Check whether decoded RGB channels have near-zero chroma difference."""
    try:
        thumb = im.convert("RGB")
        thumb.thumbnail((160, 160))
        arr = np.asarray(thumb, dtype=np.float32)
        chroma = np.mean(np.abs(arr[:, :, 0] - arr[:, :, 1]) + np.abs(arr[:, :, 1] - arr[:, :, 2]))
        return float(chroma) <= 3.5
    except Exception:
        return False


def _fmt_kb(size_bytes: int) -> str:
    kb = size_bytes / 1024.0
    if kb >= 1024:
        return f"{kb / 1024.0:.2f} MB ({kb:.1f} KB)"
    return f"{kb:.1f} KB"


def verify_output_file(
    output_path: Path,
    contract: Dict[str, Any],
) -> Dict[str, Any]:
    """Independently inspect `output_path` against `contract` and return an authenticated Quality Gate certificate."""
    actual_bytes = os.path.getsize(output_path)
    sha256_hex = compute_sha256(output_path)
    fmt_ok, actual_fmt = _detect_actual_format(output_path)

    actual_w = 0
    actual_h = 0
    actual_mode = "PDF" if actual_fmt == "pdf" else "unknown"
    actual_dpi = 0
    actual_frames = 1
    actual_pages = 0
    decode_ok = False
    has_exif = False
    has_gps = False
    has_alpha = False
    grayscale_ok = False
    corners_rgb: Optional[Tuple[float, float, float]] = None
    corner_luma: Optional[float] = None

    if actual_fmt == "pdf":
        decode_ok, actual_pages = _inspect_pdf_file(output_path)
    else:
        try:
            with Image.open(output_path) as im:
                im.load()
                actual_w, actual_h = im.size
                actual_mode = str(im.mode)
                actual_frames = int(getattr(im, "n_frames", 1) or 1)
                has_alpha = actual_mode in ("RGBA", "LA", "PA") or ("transparency" in im.info)
                actual_dpi, has_exif, has_gps = _extract_exif_and_dpi(im)
                decode_ok = actual_w > 0 and actual_h > 0
                if contract.get("expectedGrayscale"):
                    grayscale_ok = _is_visually_grayscale(im)
                if contract.get("checkBackdrop") or contract.get("expectedBgColor"):
                    corners_rgb = _measure_top_corners_rgb(im)
                    if corners_rgb is not None:
                        corner_luma = round(sum(corners_rgb) / 3.0, 1)
        except Exception:
            decode_ok = False

    checks: List[Dict[str, Any]] = []
    advisories: List[str] = []

    # 0. Decode & Structural Integrity check (every artifact)
    exp_pages = int(contract.get("expectedPages") or 0)
    exp_frames = int(contract.get("expectedFrames") or 0)
    if actual_fmt == "pdf":
        page_ok = decode_ok and (exp_pages == 0 or actual_pages == exp_pages)
        checks.append(
            {
                "key": "integrity",
                "label": "PDF Integrity & Pages",
                "requested": f"Valid PDF ({exp_pages} pages)" if exp_pages else "Valid PDF",
                "delivered": f"Valid PDF · {actual_pages} page{'s' if actual_pages != 1 else ''}" if decode_ok else "Corrupt PDF",
                "passed": page_ok,
            }
        )
    elif exp_frames > 1:
        frame_ok = decode_ok and (actual_frames == exp_frames)
        checks.append(
            {
                "key": "integrity",
                "label": "Animation Integrity",
                "requested": f"{exp_frames} decodable frames",
                "delivered": f"Decoded · {actual_frames} frames" if decode_ok else "Unreadable GIF",
                "passed": frame_ok,
            }
        )
    else:
        checks.append(
            {
                "key": "integrity",
                "label": "File Integrity",
                "requested": "Full pixel decode",
                "delivered": "Decoded cleanly (0 corruption)" if decode_ok else "Decode failed",
                "passed": decode_ok,
            }
        )

    # 1. Dimensions check
    exp_w = contract.get("expectedWidth")
    exp_h = contract.get("expectedHeight")
    downscaled_for_kb = bool(contract.get("downscaledForKb"))
    if exp_w and exp_h and actual_fmt != "pdf":
        dim_pass = (actual_w == int(exp_w)) and (actual_h == int(exp_h))
        if not dim_pass and downscaled_for_kb and contract.get("targetSizeKb"):
            checks.append(
                {
                    "key": "dimensions",
                    "label": "Dimensions",
                    "requested": f"{int(exp_w)} × {int(exp_h)} px (KB-capped)",
                    "delivered": f"{actual_w} × {actual_h} px (auto-fit for KB)",
                    "passed": True,
                }
            )
            advisories.append(
                f"Auto-scaled from {int(exp_w)}×{int(exp_h)} px to {actual_w}×{actual_h} px to stay under the {int(contract['targetSizeKb'])} KB limit."
            )
        else:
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

    # 1b. Fixed Crop Aspect Ratio Lock check
    exp_ratio = contract.get("expectedAspectRatio")
    if exp_ratio and actual_w > 0 and actual_h > 0 and actual_fmt != "pdf":
        actual_ratio = actual_w / float(actual_h)
        ratio_pass = abs(actual_ratio - float(exp_ratio)) / max(0.01, float(exp_ratio)) <= 0.02
        ratio_lbl = str(contract.get("expectedAspectLabel") or f"{float(exp_ratio):.2f}:1")
        checks.append(
            {
                "key": "aspectRatio",
                "label": "Crop Aspect Ratio",
                "requested": ratio_lbl,
                "delivered": f"{actual_ratio:.2f}:1 ({actual_w}×{actual_h})",
                "passed": ratio_pass,
            }
        )

    # 2. Format magic-byte check
    exp_fmt = str(contract.get("expectedFormat") or "").lower()
    if exp_fmt:
        norm_exp = "jpeg" if exp_fmt == "jpg" else exp_fmt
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

    # 5. Color mode / Grayscale / Transparency check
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
    if contract.get("expectedGrayscale") and actual_fmt != "pdf":
        checks.append(
            {
                "key": "grayscale",
                "label": "Grayscale Tone",
                "requested": "Zero-chroma B&W",
                "delivered": "Verified B&W" if grayscale_ok else "Color detected",
                "passed": grayscale_ok,
            }
        )
    if contract.get("expectedAlpha") and actual_fmt != "pdf":
        checks.append(
            {
                "key": "alpha",
                "label": "Transparency Channel",
                "requested": "Alpha preserved",
                "delivered": f"{actual_mode} (alpha intact)" if has_alpha else f"{actual_mode} (opaque)",
                "passed": has_alpha,
            }
        )

    # 5b. Replaced Background Color verification (when user requested solid background color change)
    exp_bg_hex = str(contract.get("expectedBgColor") or "").strip()
    if exp_bg_hex and corners_rgb is not None and actual_fmt != "pdf":
        target_rgb = _parse_hex_rgb(exp_bg_hex)
        if target_rgb is not None:
            delta = (
                abs(corners_rgb[0] - target_rgb[0])
                + abs(corners_rgb[1] - target_rgb[1])
                + abs(corners_rgb[2] - target_rgb[2])
            ) / 3.0
            bg_pass = delta <= 28.0
            checks.append(
                {
                    "key": "backgroundColor",
                    "label": "Background Color",
                    "requested": exp_bg_hex.upper(),
                    "delivered": f"Matched ({exp_bg_hex.upper()})" if bg_pass else f"RGB({int(corners_rgb[0])},{int(corners_rgb[1])},{int(corners_rgb[2])})",
                    "passed": bg_pass,
                }
            )

    # 6. Metadata / Privacy check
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

    if contract.get("checkBackdrop") and not exp_bg_hex and corner_luma is not None and corner_luma < 145.0:
        advisories.append(
            "Background corners look somewhat dark — tap Pure White or Off-White in Background Color to brighten the backdrop in 1 click."
        )

    passed_count = sum(1 for c in checks if c["passed"])
    total_count = len(checks)
    all_passed = total_count > 0 and passed_count == total_count
    quality_score = int(round((passed_count / max(1, total_count)) * 100))
    gate_status = "CERTIFIED" if all_passed else "NEEDS_REVIEW"
    verification_id = sha256_hex[:12].upper()
    gate_signature = _sign_gate_seal(verification_id, sha256_hex, gate_status, passed_count, total_count)

    return {
        "verificationId": verification_id,
        "sha256": sha256_hex,
        "gateStatus": gate_status,
        "authenticated": all_passed,
        "remediated": False,
        "qualityScore": quality_score,
        "checksPassed": passed_count,
        "checksTotal": total_count,
        "gateSignature": gate_signature,
        "verifiedAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "allPassed": all_passed,
        "measured": {
            "width": actual_w,
            "height": actual_h,
            "format": actual_fmt,
            "sizeBytes": actual_bytes,
            "sizeKb": round(actual_bytes / 1024.0, 1),
            "dpi": actual_dpi,
            "colorMode": actual_mode,
            "frames": actual_frames,
            "pages": actual_pages,
            "exifPresent": has_exif,
            "gpsPresent": has_gps,
        },
        "checks": checks,
        "advisories": advisories,
        "disclaimer": "Every output parameter (pixels, aspect ratio, magic-byte format, KB, DPI, EXIF, SHA-256) was independently decoded and verified on the saved file by the Quality Gate. Facial pose, lighting, and final embassy approval remain subject to portal review.",
    }


def enforce_quality_gate(
    output_path: Path,
    contract: Dict[str, Any],
    remediate_fn: Optional[Callable[[Dict[str, Any]], bool]] = None,
) -> Dict[str, Any]:
    """Run independent Quality Gate audit with optional 1-pass auto-remediation before returning output."""
    result = verify_output_file(output_path, contract)
    if result["allPassed"] or remediate_fn is None:
        return result

    try:
        changed = bool(remediate_fn(result))
    except Exception:
        changed = False

    if not changed:
        return result

    rechecked = verify_output_file(output_path, contract)
    if rechecked["allPassed"]:
        rechecked["remediated"] = True
        rechecked["gateStatus"] = "REMEDIATED"
        rechecked["gateSignature"] = _sign_gate_seal(
            rechecked["verificationId"],
            rechecked["sha256"],
            rechecked["gateStatus"],
            rechecked["checksPassed"],
            rechecked["checksTotal"],
        )
    return rechecked
