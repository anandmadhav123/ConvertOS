"""High-fidelity image conversion and sample generation engine (Pillow + macOS sips)."""

import io
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import numpy as np
import PIL
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps, features

from formats import DEFAULT_OPTIONS, FORMAT_MAP, RESOLUTION_MAP
from security import validate_image_magic_bytes
from verifier import enforce_quality_gate

# Pillow parses untrusted uploads. Refuse to run on releases with known decoder advisories (11.3.0 had 24,
# including PSD/TIFF/BMP-RLE/JPEG 2000 memory-safety bugs) -- see requirements.txt.
MIN_PILLOW_VERSION = (13, 0, 0)
_pillow_version = tuple(int(p) if p.isdigit() else 0 for p in PIL.__version__.split(".")[:3])
if _pillow_version < MIN_PILLOW_VERSION:
    raise RuntimeError(
        f"Pillow {PIL.__version__} is too old; ConvertOS requires Pillow >= "
        f"{'.'.join(map(str, MIN_PILLOW_VERSION))}. Run: pip install -r requirements.txt"
    )

# Hard pixel budget for any decoded or produced raster (default 200 MP: fits 157 MP studio/panorama photos,
# rejects decompression bombs such as a 380 KB PNG declaring 20000x20000 = 400 MP). Override via env.
MAX_IMAGE_PIXELS = max(1_000_000, int(os.environ.get("MAX_IMAGE_PIXELS", "200000000")))
# Pillow warns above this and raises DecompressionBombError above 2x; ensure_pixel_budget() is the strict gate.
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS

HAS_SIPS = shutil.which("sips") is not None
HAS_PILLOW_AVIF = bool(features.check("avif"))

# ---------------------------------------------------------------------------
# Decoder allowlist
# ---------------------------------------------------------------------------
# Image.open() picks a decoder by sniffing content -- not by extension or Content-Type -- out of ~43 registered
# openers (EPS/Ghostscript, FPX, McIdas, MSP, SPIDER, TGA, ...). So passing the magic-byte gate as "ico" did not
# stop a TGA (same 00 00 02 00 prefix) from reaching the TGA decoder, and any file Pillow failed on was handed to
# macOS ImageIO (sips), a second and far larger parser. Now every upload is decoded by exactly ONE engine, chosen
# from its verified signature, restricted to the plugin(s) for that signature.
#
# Upload kind (from security.validate_image_magic_bytes) -> the only Pillow plugin IDs allowed to parse it.
PILLOW_DECODERS: Dict[str, Tuple[str, ...]] = {
    "png": ("PNG",),
    "jpeg": ("JPEG",),  # the JPEG plugin's factory also yields MPO (multi-picture JPEG)
    "gif": ("GIF",),
    "webp": ("WEBP",),
    "avif": ("AVIF",),
    "bmp": ("BMP",),
    "tiff": ("TIFF",),
    "ico": ("ICO", "CUR"),  # 00 00 01 00 / 00 00 02 00 -- each plugin accepts only its own prefix
    "psd": ("PSD",),
    "jp2": ("JPEG2000",),
    "qoi": ("QOI",),
    "ppm": ("PPM",),
}
# Kinds decoded by macOS ImageIO via sips: ONLY formats Pillow cannot decode itself. ImageIO is never a fallback for
# a file Pillow rejected.
SIPS_DECODE_KINDS = frozenset({"heic"} | (set() if HAS_PILLOW_AVIF else {"avif"}))
# Pillow decoders for files the server writes itself (sips PNG intermediates, TIFF output previews).
INTERNAL_DECODERS = ("PNG", "TIFF")

# What uploads may be by default: the formats the UI advertises. JPEG 2000, QOI and PPM are opt-in -- JPEG 2000 in
# particular runs the bundled OpenJPEG, a recurring source of memory-safety bugs.
DEFAULT_INPUT_KINDS = ("png", "jpeg", "gif", "webp", "avif", "bmp", "tiff", "ico", "heic", "psd")
KNOWN_INPUT_KINDS = frozenset(PILLOW_DECODERS) | {"heic"}


def _parse_allowed_input_kinds(raw: str) -> frozenset:
    """ALLOWED_INPUT_FORMATS, e.g. "png,jpeg,webp". Empty -> DEFAULT_INPUT_KINDS. Unknown names fail startup."""
    kinds = {k.strip().lower() for k in (raw or "").split(",") if k.strip()}
    kinds = {"jpeg" if k == "jpg" else "tiff" if k == "tif" else k for k in kinds}
    if not kinds:
        return frozenset(DEFAULT_INPUT_KINDS)
    unknown = kinds - KNOWN_INPUT_KINDS
    if unknown:
        raise ValueError(
            f"ALLOWED_INPUT_FORMATS has unknown format(s) {sorted(unknown)}; choose from {sorted(KNOWN_INPUT_KINDS)}"
        )
    return frozenset(kinds)


ALLOWED_INPUT_KINDS = _parse_allowed_input_kinds(os.environ.get("ALLOWED_INPUT_FORMATS", ""))


def _lock_pillow_openers() -> Tuple[str, ...]:
    """Unregister every Pillow opener the allowlist doesn't need (process-wide), so even an Image.open() call that
    forgets formats= -- here or in a library -- cannot reach EPS, FPX, McIdas, SPIDER, etc. init() imports every
    plugin first; each registers only on first import, so nothing can re-register later."""
    Image.init()
    keep = set(INTERNAL_DECODERS)
    for kind in ALLOWED_INPUT_KINDS:
        keep.update(PILLOW_DECODERS.get(kind, ()))
    for fmt_id in list(Image.OPEN):
        if fmt_id not in keep:
            del Image.OPEN[fmt_id]
    Image.ID[:] = [fmt_id for fmt_id in Image.ID if fmt_id in keep]  # in place: Image.open() checks `formats is ID`
    return tuple(sorted(Image.OPEN))


PILLOW_OPENERS = _lock_pillow_openers()


def available_input_kinds() -> Tuple[str, ...]:
    """Allowed upload formats that this host can actually decode (HEIC needs macOS sips)."""
    return tuple(sorted(k for k in ALLOWED_INPUT_KINDS if k not in SIPS_DECODE_KINDS or HAS_SIPS))


class ImageTooLargeError(ValueError):
    """Decoding or producing an image would exceed the MAX_IMAGE_PIXELS budget (maps to HTTP 413)."""


class UnsupportedImageError(ValueError):
    """The file's verified format is not on the decoder allowlist or has no decoder on this host (HTTP 415)."""


def ensure_pixel_budget(width: int, height: int, what: str = "Image") -> None:
    pixels = int(width) * int(height)
    if pixels > MAX_IMAGE_PIXELS:
        raise ImageTooLargeError(
            f"{what} is {int(width)}x{int(height)} ({pixels / 1e6:.0f} MP), which exceeds the "
            f"{MAX_IMAGE_PIXELS / 1e6:.0f} MP limit."
        )

RESAMPLE_MAP = {
    "lanczos": Image.Resampling.LANCZOS,
    "bicubic": Image.Resampling.BICUBIC,
    "bilinear": Image.Resampling.BILINEAR,
    "nearest": Image.Resampling.NEAREST,
}

JPEG_SUBSAMPLING_MAP = {
    "4:4:4": 0,
    "4:2:2": 1,
    "4:2:0": 2,
}


def hex_to_rgb(hex_color: str) -> Tuple[int, int, int]:
    c = (hex_color or "#FFFFFF").lstrip("#")
    if len(c) != 6:
        return (255, 255, 255)
    try:
        return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))
    except ValueError:
        return (255, 255, 255)


def flatten_alpha(img: Image.Image, bg_hex: str) -> Image.Image:
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, hex_to_rgb(bg_hex))
        bg.paste(rgba, mask=rgba.split()[3])
        return bg
    if img.mode != "RGB":
        return img.convert("RGB")
    return img


def _sips_dimensions(filepath: Path) -> Tuple[int, int]:
    """Read pixel dimensions from the header via sips WITHOUT decoding the raster."""
    out = subprocess.run(
        ["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(filepath)],
        capture_output=True, text=True, timeout=30,
    ).stdout
    w = re.search(r"pixelWidth:\s*(\d+)", out)
    h = re.search(r"pixelHeight:\s*(\d+)", out)
    if not (w and h):
        raise ValueError("Could not read image dimensions.")
    return int(w.group(1)), int(h.group(1))


def _too_large() -> ImageTooLargeError:
    """Callers chain the original DecompressionBombError via `raise _too_large() from exc`."""
    return ImageTooLargeError(f"Image exceeds the {MAX_IMAGE_PIXELS / 1e6:.0f} MP limit.")


def _open_with_pillow(filepath: Path, decoders: Tuple[str, ...], label: str, load_pixels: bool) -> Image.Image:
    """Open with ONLY the given Pillow plugins. An explicit formats= tuple is never widened by Pillow."""
    try:
        img = Image.open(filepath, formats=decoders)
    except Image.DecompressionBombError as exc:
        raise _too_large() from exc
    except Exception as exc:  # UnidentifiedImageError's message embeds the server-side path: don't echo it
        raise ValueError(f"File is not a valid {label} image.") from exc
    try:
        ensure_pixel_budget(img.width, img.height)
        if load_pixels:
            img.load()
        return img
    except Image.DecompressionBombError as exc:
        img.close()
        raise _too_large() from exc
    except BaseException:
        img.close()
        raise


def _open_with_sips(filepath: Path, temp_dir: Path, label: str) -> Image.Image:
    """Decode via macOS ImageIO (HEIC only). The budget is checked from header dimensions before decoding."""
    ensure_pixel_budget(*_sips_dimensions(filepath))
    intermediate = temp_dir / f"sips_decode_{uuid.uuid4().hex}.png"
    try:
        try:
            subprocess.run(
                ["sips", "-s", "format", "png", str(filepath), "--out", str(intermediate)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except subprocess.CalledProcessError as exc:
            raise ValueError(f"File is not a valid {label} image.") from exc
        img = _open_with_pillow(intermediate, ("PNG",), "PNG", load_pixels=True)  # fully loaded: file is deleted
        return img
    finally:
        try:
            intermediate.unlink(missing_ok=True)
        except OSError:
            pass


def open_any_image(filepath: Path, temp_dir: Path, load_pixels: bool = True) -> Tuple[Image.Image, Dict[str, Any]]:
    """Open an uploaded image with exactly one decoder, chosen from its verified file signature.

    * The format comes from the leading signature bytes (never the filename) and must be in ALLOWED_INPUT_KINDS,
      otherwise UnsupportedImageError (HTTP 415).
    * Pillow is restricted to that format's plugin(s) via formats=, so a file can't be steered to another decoder.
    * macOS ImageIO (sips) handles only formats Pillow can't (HEIC). It is never a fallback for a file Pillow
      rejected, so a malformed PNG/TIFF/PSD/camera RAW can no longer reach ImageIO's parsers.
    * The pixel budget is enforced from header dimensions BEFORE any raster is decoded."""
    is_image, kind = validate_image_magic_bytes(filepath)
    if not is_image:
        raise UnsupportedImageError(kind)  # kind carries the rejection message
    label = kind.upper()
    if kind not in ALLOWED_INPUT_KINDS:
        raise UnsupportedImageError(f"{label} uploads are not enabled on this server.")

    if kind in SIPS_DECODE_KINDS:
        if not HAS_SIPS:
            raise UnsupportedImageError(f"{label} decoding needs macOS sips, which this server does not have.")
        img = _open_with_sips(filepath, temp_dir, label)
        fmt_name = kind
        has_alpha = img.mode in ("RGBA", "LA", "PA")
    else:
        img = _open_with_pillow(filepath, PILLOW_DECODERS[kind], label, load_pixels)
        fmt_name = (img.format or kind).lower()
        has_alpha = img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info

    meta = {
        "format": fmt_name,
        "width": img.width,
        "height": img.height,
        "hasAlpha": has_alpha,
        "mode": img.mode,
    }
    return img, meta


def sanitize_base_name(filename: str) -> str:
    stem = Path(filename).stem
    safe = "".join(ch for ch in stem if ch.isalnum() or ch in (" ", ".", "_", "-")).strip()
    return safe or "image"


def apply_resize(
    img: Image.Image,
    target_w: int,
    target_h: int,
    fit_mode: str,
    resample: Image.Resampling,
    supports_alpha: bool,
    bg_hex: str,
) -> Image.Image:
    if target_w <= 0 or target_h <= 0:
        return img

    if fit_mode == "fill":
        return img.resize((target_w, target_h), resample=resample)

    if fit_mode == "cover":
        return ImageOps.fit(img, (target_w, target_h), method=resample)

    if fit_mode == "contain":
        contained = ImageOps.contain(img, (target_w, target_h), method=resample)
        if supports_alpha:
            canvas = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
            src = contained.convert("RGBA")
        else:
            canvas = Image.new("RGB", (target_w, target_h), hex_to_rgb(bg_hex))
            src = flatten_alpha(contained, bg_hex)
        offset = ((target_w - src.width) // 2, (target_h - src.height) // 2)
        if src.mode == "RGBA":
            canvas.paste(src, offset, mask=src.split()[3])
        else:
            canvas.paste(src, offset)
        return canvas

    # Default: "inside" (fit within box preserving aspect ratio, without enlarging)
    if img.width <= target_w and img.height <= target_h:
        return img
    return ImageOps.contain(img, (target_w, target_h), method=resample)


def convert_image(
    source_path: Path,
    original_name: str,
    raw_options: Dict[str, Any],
    outputs_root: Path,
) -> Dict[str, Any]:
    started = time.perf_counter()

    opts = {**DEFAULT_OPTIONS, **(raw_options or {})}
    fmt = str(opts.get("format", "webp")).lower()
    fmt_def = FORMAT_MAP.get(fmt)
    if not fmt_def:
        raise ValueError(f"Unsupported output format: {fmt}")

    conversion_id = str(uuid.uuid4())
    out_dir = outputs_root / conversion_id
    out_dir.mkdir(parents=True, exist_ok=True)

    base_name = sanitize_base_name(original_name)
    output_name = f"{base_name}.{fmt_def['extension']}"
    output_path = out_dir / output_name
    preview_path = output_path

    img, _ = open_any_image(source_path, out_dir)

    # Preserve EXIF & ICC if requested
    exif_bytes = img.info.get("exif") if opts.get("keepMetadata") else None
    icc_profile = img.info.get("icc_profile") if opts.get("keepMetadata") else None

    # 1. Auto-orient via EXIF then apply explicit transforms
    img = ImageOps.exif_transpose(img)

    rotate_deg = int(opts.get("rotate", 0)) % 360
    if rotate_deg == 90:
        img = img.transpose(Image.Transpose.ROTATE_270)  # clockwise 90
    elif rotate_deg == 180:
        img = img.transpose(Image.Transpose.ROTATE_180)
    elif rotate_deg == 270:
        img = img.transpose(Image.Transpose.ROTATE_90)  # clockwise 270

    if opts.get("flipH"):
        img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if opts.get("flipV"):
        img = img.transpose(Image.Transpose.FLIP_TOP_BOTTOM)

    # 2. Dimensions / Resize
    resample = RESAMPLE_MAP.get(str(opts.get("resample", "lanczos")), Image.Resampling.LANCZOS)
    fit_mode = str(opts.get("fitMode", "inside"))
    bg_hex = str(opts.get("backgroundColor", "#FFFFFF"))

    if fmt == "ico":
        ico_size = max(16, min(256, int(opts.get("icoSize", 256))))
        ico_fit = "contain" if fit_mode == "inside" else fit_mode
        img = apply_resize(img, ico_size, ico_size, ico_fit, resample, True, bg_hex)
    else:
        resize_mode = str(opts.get("resizeMode", "original"))
        if resize_mode == "scale":
            scale_pct = max(10, min(400, int(opts.get("scalePercent", 100))))
            if scale_pct != 100:
                new_w = max(1, round(img.width * scale_pct / 100))
                new_h = max(1, round(img.height * scale_pct / 100))
                ensure_pixel_budget(new_w, new_h, "Scaled output")
                img = img.resize((new_w, new_h), resample=resample)
        elif resize_mode == "upscale":
            factor = 4 if int(opts.get("upscaleFactor", 2)) >= 4 else 2
            # Cap upscaled max edge to 8000px to stay fast and memory-safe
            max_edge = max(img.width, img.height)
            eff_scale = min(float(factor), 8000.0 / max(1, max_edge))
            if eff_scale > 1.01:
                new_w = max(1, round(img.width * eff_scale))
                new_h = max(1, round(img.height * eff_scale))
                img = img.resize((new_w, new_h), resample=Image.Resampling.LANCZOS)
                # Subtle edge-crispness pass so upscaled detail stays sharp
                img = img.filter(ImageFilter.UnsharpMask(radius=1.1, percent=85, threshold=3))
        elif resize_mode == "preset":
            preset = RESOLUTION_MAP.get(str(opts.get("resolutionPreset", "1080p")))
            if preset:
                img = apply_resize(
                    img,
                    preset["width"],
                    preset["height"],
                    fit_mode,
                    resample,
                    fmt_def["supportsAlpha"],
                    bg_hex,
                )

    # 3. Tone adjustments
    if opts.get("grayscale"):
        if img.mode == "RGBA":
            alpha = img.split()[3]
            gray = ImageOps.grayscale(img.convert("RGB")).convert("RGB")
            img = Image.merge("RGBA", (*gray.split(), alpha))
        else:
            img = ImageOps.grayscale(img).convert("RGB")

    if opts.get("autoContrast"):
        if img.mode == "RGBA":
            alpha = img.split()[3]
            rgb = ImageOps.autocontrast(img.convert("RGB"), cutoff=1)
            img = Image.merge("RGBA", (*rgb.split(), alpha))
        else:
            img = ImageOps.autocontrast(img.convert("RGB"), cutoff=1)

    sharpen = str(opts.get("sharpen", "none"))
    if sharpen == "subtle":
        img = img.filter(ImageFilter.UnsharpMask(radius=1.2, percent=90, threshold=3))
    elif sharpen == "crisp":
        img = img.filter(ImageFilter.UnsharpMask(radius=1.8, percent=175, threshold=2))

    # 4. Format-specific encoding
    quality = max(1, min(100, int(opts.get("quality", 85))))
    target_kb = max(0, int(opts.get("targetSizeKb", 0)))
    dpi_val = int(opts.get("dpi", 0))
    meta_kwargs: Dict[str, Any] = {}
    if exif_bytes:
        meta_kwargs["exif"] = exif_bytes
    if icc_profile:
        meta_kwargs["icc_profile"] = icc_profile
    if dpi_val > 0:
        meta_kwargs["dpi"] = (dpi_val, dpi_val)

    def _encode_to_target_kb(
        working_img: Image.Image,
        fmt_name: str,
        max_kb: int,
    ) -> Tuple[bytes, Image.Image]:
        """Binary-search quality (with gentle scale fallback) to guarantee output <= max_kb."""
        max_bytes = max(4096, int(max_kb * 1024 * 0.985))
        cur = working_img

        def _try_save(im: Image.Image, q: int) -> bytes:
            b = io.BytesIO()
            if fmt_name == "jpeg":
                flatten_alpha(im, bg_hex).save(
                    b,
                    format="JPEG",
                    quality=q,
                    progressive=bool(opts.get("progressive", True)),
                    optimize=True,
                    subsampling=2,
                    **meta_kwargs,
                )
            elif fmt_name == "webp":
                (im if im.mode in ("RGB", "RGBA") else im.convert("RGBA")).save(
                    b,
                    format="WEBP",
                    quality=q,
                    lossless=False,
                    method=max(0, min(6, int(opts.get("method", 4)))),
                    **{k: v for k, v in meta_kwargs.items() if k != "dpi"},
                )
            elif fmt_name == "avif":
                (im if im.mode in ("RGB", "RGBA") else im.convert("RGBA")).save(
                    b,
                    format="AVIF",
                    quality=q,
                    speed=max(0, min(10, int(opts.get("avifSpeed", 6)))),
                    subsampling="4:2:0",
                    **{k: v for k, v in meta_kwargs.items() if k != "dpi"},
                )
            elif fmt_name == "png":
                colors_n = max(16, min(256, int(round(16 + (q / 100.0) * 240))))
                if im.mode == "RGBA":
                    qim = im.quantize(colors=colors_n, method=Image.Quantize.FASTOCTREE)
                else:
                    qim = im.convert("RGB").quantize(colors=colors_n, method=Image.Quantize.MEDIANCUT)
                qim.save(b, format="PNG", compress_level=9, optimize=True)
            elif fmt_name == "heic" and HAS_SIPS:
                st_p = out_dir / "stage_kb.png"
                st_h = out_dir / "stage_kb.heic"
                (im if im.mode in ("RGB", "RGBA") else im.convert("RGBA")).save(st_p, format="PNG", compress_level=1)
                subprocess.run(
                    ["sips", "-s", "format", "heic", "-s", "formatOptions", str(q), str(st_p), "--out", str(st_h)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                raw_h = st_h.read_bytes()
                st_p.unlink(missing_ok=True)
                st_h.unlink(missing_ok=True)
                return raw_h
            return b.getvalue()

        for _scale_attempt in range(6):
            # Binary search quality 12..95
            low, high = 12, 95
            best: Optional[bytes] = None
            while low <= high:
                mid = (low + high) // 2
                cand = _try_save(cur, mid)
                if len(cand) <= max_bytes:
                    best = cand
                    low = mid + 1
                else:
                    high = mid - 1
            if best is not None:
                return best, cur
            # Gently downscale 78% if even quality=12 exceeds target KB
            nw = max(64, int(cur.width * 0.78))
            nh = max(64, int(cur.height * 0.78))
            if nw == cur.width and nh == cur.height:
                break
            cur = cur.resize((nw, nh), resample=Image.Resampling.LANCZOS)

        return _try_save(cur, 12), cur

    # Capture exact user-requested dimensions before KB compression (so Quality Gate catches silent drift)
    requested_w, requested_h = img.width, img.height
    downscaled_for_kb = False

    if target_kb > 0 and fmt in ("webp", "avif", "jpeg", "png", "heic"):
        out_bytes, final_im = _encode_to_target_kb(img, fmt, target_kb)
        output_path.write_bytes(out_bytes)
        img = final_im
        downscaled_for_kb = (img.width != requested_w) or (img.height != requested_h)
        if fmt == "heic" and HAS_SIPS:
            preview_path = out_dir / "preview.png"
            subprocess.run(
                ["sips", "-s", "format", "png", str(output_path), "--out", str(preview_path)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    elif fmt == "webp":
        save_img = img if img.mode in ("RGB", "RGBA") else img.convert("RGBA")
        save_img.save(
            output_path,
            format="WEBP",
            quality=quality,
            lossless=bool(opts.get("lossless", False)),
            exact=bool(opts.get("exact", False)),
            method=max(0, min(6, int(opts.get("method", 4)))),
            **{k: v for k, v in meta_kwargs.items() if k != "dpi"},
        )

    elif fmt == "avif":
        save_img = img if img.mode in ("RGB", "RGBA") else img.convert("RGBA")
        subsampling = str(opts.get("subsampling", "4:2:0"))
        if subsampling not in ("4:4:4", "4:2:2", "4:2:0"):
            subsampling = "4:2:0"
        save_img.save(
            output_path,
            format="AVIF",
            quality=quality,
            speed=max(0, min(10, int(opts.get("avifSpeed", 6)))),
            subsampling=subsampling,
            **{k: v for k, v in meta_kwargs.items() if k != "dpi"},
        )

    elif fmt == "heic":
        if not HAS_SIPS:
            raise RuntimeError("HEIC conversion requires macOS sips.")
        stage_png = out_dir / "stage.png"
        save_img = img if img.mode in ("RGB", "RGBA") else img.convert("RGBA")
        save_img.save(stage_png, format="PNG", compress_level=1)
        subprocess.run(
            [
                "sips",
                "-s",
                "format",
                "heic",
                "-s",
                "formatOptions",
                str(quality),
                str(stage_png),
                "--out",
                str(output_path),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        # Render actual HEIC decode back to preview PNG so Before/After reflects true HEIC compression
        preview_path = out_dir / "preview.png"
        subprocess.run(
            ["sips", "-s", "format", "png", str(output_path), "--out", str(preview_path)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        stage_png.unlink(missing_ok=True)

    elif fmt == "jpeg":
        save_img = flatten_alpha(img, bg_hex)
        sub_key = str(opts.get("subsampling", "4:2:0"))
        save_img.save(
            output_path,
            format="JPEG",
            quality=quality,
            progressive=bool(opts.get("progressive", True)),
            optimize=bool(opts.get("optimize", True)),
            subsampling=JPEG_SUBSAMPLING_MAP.get(sub_key, 2),
            **meta_kwargs,
        )

    elif fmt == "png":
        save_img = img
        if opts.get("quantize"):
            colors = max(16, min(256, int(opts.get("colors", 256))))
            dither_val = Image.Dither.FLOYDSTEINBERG if opts.get("dither", True) else Image.Dither.NONE
            if save_img.mode == "RGBA":
                save_img = save_img.quantize(
                    colors=colors,
                    method=Image.Quantize.FASTOCTREE,
                    dither=dither_val,
                )
            else:
                save_img = save_img.convert("RGB").quantize(
                    colors=colors,
                    method=Image.Quantize.MEDIANCUT,
                    dither=dither_val,
                )
        elif save_img.mode not in ("RGB", "RGBA", "L", "LA", "P"):
            save_img = save_img.convert("RGBA")

        save_img.save(
            output_path,
            format="PNG",
            compress_level=max(0, min(9, int(opts.get("compressionLevel", 6)))),
            optimize=bool(opts.get("optimize", True)),
            **({k: v for k, v in meta_kwargs.items() if k == "icc_profile"}),
        )

    elif fmt == "tiff":
        comp = str(opts.get("tiffCompression", "tiff_lzw"))
        valid_comps = {"tiff_lzw", "tiff_adobe_deflate", "packbits", "jpeg", "raw"}
        if comp not in valid_comps:
            comp = "tiff_lzw"
        save_img = flatten_alpha(img, bg_hex) if comp == "jpeg" else (
            img if img.mode in ("RGB", "RGBA") else img.convert("RGBA")
        )
        tiff_kw: Dict[str, Any] = {"compression": comp}
        if comp == "jpeg":
            tiff_kw["quality"] = quality
        save_img.save(output_path, format="TIFF", **tiff_kw, **meta_kwargs)

        # Sidecar preview PNG so all browsers render TIFF preview cleanly
        preview_path = out_dir / "preview.png"
        with Image.open(output_path, formats=("TIFF",)) as decoded:
            decoded.convert("RGBA").save(preview_path, format="PNG", compress_level=4)

    elif fmt == "gif":
        colors = max(16, min(256, int(opts.get("colors", 256))))
        dither_val = Image.Dither.FLOYDSTEINBERG if opts.get("dither", True) else Image.Dither.NONE
        if img.mode == "RGBA":
            # Preserve 1-bit transparency cleanly for GIF
            alpha = img.split()[3]
            rgb = img.convert("RGB")
            pal = rgb.quantize(colors=max(2, colors - 1), method=Image.Quantize.MEDIANCUT, dither=dither_val)
            mask = Image.eval(alpha, lambda a: 255 if a <= 128 else 0)
            pal.paste(colors - 1, mask)
            pal.save(
                output_path,
                format="GIF",
                optimize=bool(opts.get("optimize", True)),
                transparency=colors - 1,
            )
        else:
            pal = img.convert("RGB").quantize(colors=colors, method=Image.Quantize.MEDIANCUT, dither=dither_val)
            pal.save(output_path, format="GIF", optimize=bool(opts.get("optimize", True)))

    elif fmt == "bmp":
        bit_depth = int(opts.get("bmpBitDepth", 32))
        if bit_depth == 24:
            save_img = flatten_alpha(img, bg_hex)
        else:
            save_img = img.convert("RGBA")
        save_img.save(output_path, format="BMP")

        preview_path = out_dir / "preview.png"
        save_img.save(preview_path, format="PNG", compress_level=4)

    elif fmt == "ico":
        ico_size = max(16, min(256, int(opts.get("icoSize", 256))))
        if opts.get("icoMultiSize", True):
            sizes = [(s, s) for s in (16, 32, 48, 64, 128, 256) if s <= ico_size]
            if not sizes:
                sizes = [(ico_size, ico_size)]
        else:
            sizes = [(ico_size, ico_size)]
        save_img = img.convert("RGBA")
        save_img.save(output_path, format="ICO", sizes=sizes)

        preview_path = out_dir / "preview.png"
        save_img.save(preview_path, format="PNG", compress_level=6)

    elif fmt == "pdf":
        dpi = max(72, min(600, int(opts.get("pdfDpi", 150))))
        save_img = flatten_alpha(img, bg_hex)
        save_img.save(output_path, format="PDF", resolution=float(dpi), quality=quality)

        preview_path = out_dir / "preview.png"
        save_img.save(preview_path, format="PNG", compress_level=4)

    duration_ms = max(1, int((time.perf_counter() - started) * 1000))

    gate_contract: Dict[str, Any] = {
        "mode": "converter",
        "expectedFormat": fmt,
        "expectedWidth": requested_w if fmt not in ("ico", "pdf") else None,
        "expectedHeight": requested_h if fmt not in ("ico", "pdf") else None,
        "downscaledForKb": downscaled_for_kb,
        "targetSizeKb": target_kb,
        "expectedDpi": dpi_val if (dpi_val > 0 and fmt in ("jpeg", "png", "tiff", "bmp")) else 0,
        "expectedGrayscale": bool(opts.get("grayscale")) and fmt != "pdf",
        "expectedPages": 1 if fmt == "pdf" else 0,
        "stripMetadata": not bool(opts.get("keepMetadata", False)),
    }

    def _remediate_converter(v: Dict[str, Any]) -> bool:
        failed_keys = {c["key"] for c in v["checks"] if not c["passed"]}
        if fmt not in ("jpeg", "webp", "png", "avif"):
            return False
        if "fileSize" in failed_keys and target_kb > 0:
            re_bytes, re_im = _encode_to_target_kb(img, fmt, target_kb)
            output_path.write_bytes(re_bytes)
            gate_contract["downscaledForKb"] = (re_im.width != requested_w) or (re_im.height != requested_h)
            return True
        if "privacy" in failed_keys or "dpi" in failed_keys:
            clean_kwargs: Dict[str, Any] = {}
            if dpi_val > 0 and fmt in ("jpeg", "png"):
                clean_kwargs["dpi"] = (dpi_val, dpi_val)
            if fmt == "jpeg":
                flatten_alpha(img, bg_hex).save(output_path, format="JPEG", quality=quality, optimize=True, **clean_kwargs)
                return True
            if fmt == "png":
                img.save(output_path, format="PNG", compress_level=6, optimize=True, **clean_kwargs)
                return True
            if fmt == "webp":
                img.save(output_path, format="WEBP", quality=quality, method=4)
                return True
        return False

    verification = enforce_quality_gate(output_path, gate_contract, remediate_fn=_remediate_converter)
    file_size = os.path.getsize(output_path)

    return {
        "conversionId": conversion_id,
        "outputName": output_name,
        "outputPath": str(output_path),
        "previewPath": str(preview_path),
        "format": fmt,
        "mimeType": fmt_def["mimeType"],
        "size": file_size,
        "width": verification["measured"]["width"] or img.width,
        "height": verification["measured"]["height"] or img.height,
        "durationMs": duration_ms,
        "sha256": verification["sha256"],
        "verification": verification,
        "downloadUrl": f"/api/outputs/{conversion_id}/download",
        "previewUrl": f"/api/outputs/{conversion_id}/preview",
    }


def generate_sample_png(variant: str = "aurora") -> Tuple[bytes, str]:
    """Generate a rich Retina 2000x1333 sample PNG (~3-4 MB) so users can test
    asynchronous chunked upload + Pause/Resume + dramatic format savings instantly."""
    palettes = {
        "aurora": ((10, 132, 255), (94, 92, 230), (48, 209, 88), "Sequoia-Aurora.png"),
        "sunset": ((255, 55, 95), (255, 159, 10), (191, 90, 242), "Cupertino-Dusk.png"),
        "studio": ((28, 28, 32), (58, 66, 92), (100, 210, 255), "Pro-Studio-Glass.png"),
    }
    c1, c2, c3, filename = palettes.get(variant, palettes["aurora"])

    w, h = 1920, 1280
    y_lin = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    x_lin = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]

    # Smooth Apple wallpaper-style mesh gradient
    t1 = np.clip((x_lin * 0.65 + y_lin * 0.55), 0.0, 1.0)
    wave = 0.5 + 0.5 * np.sin(x_lin * 4.2 + y_lin * 2.8) * np.cos(y_lin * 3.1 - x_lin * 1.4)

    r = c1[0] * (1 - t1) + c2[0] * t1 * (1 - 0.35 * wave) + c3[0] * (0.35 * wave * t1)
    g = c1[1] * (1 - t1) + c2[1] * t1 * (1 - 0.35 * wave) + c3[1] * (0.35 * wave * t1)
    b = c1[2] * (1 - t1) + c2[2] * t1 * (1 - 0.35 * wave) + c3[2] * (0.35 * wave * t1)

    # Luminous glass orbs
    for cx, cy, rad, strength in ((0.28, 0.32, 0.36, 0.42), (0.74, 0.68, 0.34, 0.38)):
        dist = np.sqrt(((x_lin - cx) * 1.5) ** 2 + (y_lin - cy) ** 2)
        glow = np.clip(1.0 - dist / rad, 0.0, 1.0) ** 2.2 * strength
        r = r + (255 - r) * glow
        g = g + (255 - g) * glow
        b = b + (255 - b) * glow

    # Subtle micro-grain for realistic photographic compression behavior
    rng = np.random.default_rng(42 if variant == "aurora" else 99)
    noise = rng.normal(0.0, 3.2, (h, w, 1)).astype(np.float32)

    rgb = np.stack([r, g, b], axis=-1) + noise
    rgb = np.clip(rgb, 0, 255).astype(np.uint8)

    img = Image.fromarray(rgb, mode="RGB").convert("RGBA")
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Frosted minimalist geometric rings
    draw.rounded_rectangle(
        [140, 130, w - 140, h - 130],
        radius=64,
        fill=(255, 255, 255, 20),
        outline=(255, 255, 255, 72),
        width=3,
    )
    draw.ellipse(
        [w // 2 - 230, h // 2 - 230, w // 2 + 230, h // 2 + 230],
        fill=(255, 255, 255, 34),
        outline=(255, 255, 255, 110),
        width=4,
    )
    draw.ellipse(
        [w // 2 - 125, h // 2 - 125, w // 2 + 125, h // 2 + 125],
        fill=(255, 255, 255, 56),
    )

    final_img = Image.alpha_composite(img, overlay).convert("RGB")
    buf = io.BytesIO()
    final_img.save(buf, format="PNG", compress_level=1)
    return buf.getvalue(), filename
