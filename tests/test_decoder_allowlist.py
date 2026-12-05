#!/usr/bin/env python3
"""Regression tests for the image-decoder hardening (runtime + Pillow + decoder allowlist).

  D1  Runtime: Python >= 3.12, Pillow >= 13.0.0, olefile absent (no FlashPix / MIC containers)
  D2  Process-wide Pillow opener lock: only allowlisted plugins remain registered
  D3  Legitimate uploads of every enabled Pillow-decoded format still decode
  D4  Signature steering: a TGA wearing the CUR signature never reaches the TGA decoder; EPS etc. are refused
  D5  Opt-in formats (JPEG 2000 / QOI / PPM) are refused unless ALLOWED_INPUT_FORMATS enables them
  D6  Decompression bombs map to ImageTooLargeError (HTTP 413), checked before the raster is decoded
  D7  macOS ImageIO (sips) is never a fallback for a file Pillow rejected
  D8  ALLOWED_INPUT_FORMATS parsing and narrowing
  D9  HTTP status mapping at upload completion: 415 not enabled / unknown, 422 undecodable, 413 too large

Runs in-process against ``server/converter.py``; D8 spawns a short-lived interpreter and D9 a disposable server
(isolated data root, free port) -- the live server is never touched.

    .venv/bin/python tests/test_decoder_allowlist.py

Exit status is non-zero if any check fails.
"""

import importlib.util
import io
import os
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path
from typing import Any, Callable, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "server"
sys.path.insert(0, str(SERVER))

import converter  # noqa: E402  (needs server/ on sys.path)
from PIL import Image  # noqa: E402

RESULTS: List[Tuple[str, bool, str]] = []
TMP = Path(tempfile.mkdtemp(prefix="convertos-decoders-"))

# Openers that must never be reachable from an upload (sniffed-by-content parsers with a history of bugs or
# external helpers such as Ghostscript).
FORBIDDEN_OPENERS = ("EPS", "FPX", "MIC", "TGA", "SPIDER", "MCIDAS", "MSP", "PCX", "SGI", "FITS", "IM", "DDS",
                     "PCD", "XPM", "XBM", "GBR", "FLI", "IPTC", "PIXAR", "SUN", "WMF", "DCX", "BLP", "FTEX")


def check(name: str, ok: bool, evidence: str = "") -> None:
    RESULTS.append((name, bool(ok), evidence))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"\n         {evidence}" if evidence else ""))


def outcome(fn: Callable[[], Any]) -> Tuple[str, str]:
    """Run fn; return ("ok", repr) or (ExceptionName, message)."""
    try:
        return "ok", repr(fn())
    except BaseException as exc:  # noqa: BLE001 -- we want to see NameError etc. as a result, not crash
        return type(exc).__name__, str(exc)


def upload(name: str, data: bytes) -> Tuple[str, str]:
    path = TMP / name
    path.write_bytes(data)

    def _open() -> Any:
        img, meta = converter.open_any_image(path, TMP)
        img.close()
        return meta

    return outcome(_open)


# ----------------------------------------------------------------------------------------------------------
# Sample builders
# ----------------------------------------------------------------------------------------------------------
def pillow_bytes(fmt: str, mode: str = "RGB", size: Tuple[int, int] = (16, 12), **kw: Any) -> bytes:
    buf = io.BytesIO()
    Image.new(mode, size, (200, 40, 40, 255)[: len(mode)] if mode != "P" else 1).save(buf, format=fmt, **kw)
    return buf.getvalue()


def psd_bytes(w: int = 8, h: int = 6) -> bytes:
    """Minimal raw (uncompressed) 3-channel 8-bit RGB PSD -- Pillow cannot write PSD."""
    header = b"8BPS" + struct.pack(">H", 1) + b"\x00" * 6 + struct.pack(">HIIHH", 3, h, w, 8, 3)
    sections = struct.pack(">I", 0) * 3  # colour-mode data, image resources, layer & mask info
    return header + sections + struct.pack(">H", 0) + bytes([200]) * (w * h) + bytes([40]) * (w * h) * 2


def tga_as_cur() -> bytes:
    """Uncompressed true-colour TGA: id_len=0, cmap=0, type=2 -> starts 00 00 02 00, the CUR signature."""
    header = bytes([0, 0, 2, 0, 0, 0, 0, 0]) + struct.pack("<HHHH", 0, 0, 8, 8) + bytes([24, 0x20])
    return header + b"\x00\x00\xff" * 64


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def png_bomb(w: int = 20_000, h: int = 20_000) -> bytes:
    """Tiny PNG whose header declares w x h (400 MP by default) -- the raster is never there."""
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", zlib.compress(b"\x00" * 64))
            + _png_chunk(b"IEND", b""))


# ----------------------------------------------------------------------------------------------------------
# Groups
# ----------------------------------------------------------------------------------------------------------
def group_d1() -> None:
    print("\nD1  Runtime versions")
    check("Python >= 3.12", sys.version_info >= (3, 12), sys.version.split()[0])
    pil = tuple(int(p) for p in converter.PIL.__version__.split(".")[:3] if p.isdigit())
    check("Pillow >= 13.0.0", pil >= (13, 0, 0), converter.PIL.__version__)
    check("olefile is not installed (FlashPix / MIC unreachable)", importlib.util.find_spec("olefile") is None)


def group_d2() -> None:
    print("\nD2  Pillow opener lock")
    expected = set(converter.INTERNAL_DECODERS)
    for kind in converter.ALLOWED_INPUT_KINDS:
        expected.update(converter.PILLOW_DECODERS.get(kind, ()))
    registered = set(Image.OPEN)
    check("only allowlisted openers are registered", registered <= expected,
          f"registered={sorted(registered)} extra={sorted(registered - expected)}")
    check("Image.ID matches Image.OPEN", set(Image.ID) == registered, f"ID={Image.ID}")
    present = sorted(set(FORBIDDEN_OPENERS) & registered)
    check("no dangerous openers (EPS, FPX, MIC, TGA, SPIDER, ...) registered", not present, f"present={present}")

    Image.init()  # a library calling init() again must not re-register anything
    check("Image.init() does not re-register removed plugins", set(Image.OPEN) == registered,
          f"after init(): {sorted(Image.OPEN)}")

    for name, data in (("TGA", tga_as_cur()), ("EPS", b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 8 8\n")):
        kind, msg = outcome(lambda d=data: Image.open(io.BytesIO(d)))
        check(f"bare Image.open() without formats= cannot parse {name}", kind == "UnidentifiedImageError",
              f"{kind}: {msg[:120]}")


def group_d3() -> None:
    print("\nD3  Legitimate uploads still decode")
    samples = {
        "png": ("ok.png", pillow_bytes("PNG", "RGBA")),
        "jpeg": ("ok.jpg", pillow_bytes("JPEG")),
        "gif": ("ok.gif", pillow_bytes("GIF", "P")),
        "webp": ("ok.webp", pillow_bytes("WEBP", "RGBA")),
        "bmp": ("ok.bmp", pillow_bytes("BMP")),
        "tiff": ("ok.tiff", pillow_bytes("TIFF")),
        "ico": ("ok.ico", pillow_bytes("ICO", "RGBA", (32, 32))),
        "psd": ("ok.psd", psd_bytes()),
    }
    if converter.HAS_PILLOW_AVIF:
        samples["avif"] = ("ok.avif", pillow_bytes("AVIF"))
    for kind, (name, data) in samples.items():
        if kind not in converter.ALLOWED_INPUT_KINDS:
            continue
        result, detail = upload(name, data)
        check(f"{kind.upper()} upload decodes", result == "ok", f"{result}: {detail[:160]}")


def group_d4() -> None:
    print("\nD4  Signature steering / unlisted decoders")
    result, detail = upload("evil.cur", tga_as_cur())
    check("TGA disguised with the CUR signature is rejected (not decoded as TGA)",
          result == "ValueError" and "ICO" in detail, f"{result}: {detail}")
    for name, data in (
        ("x.eps", b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 8 8\n"),
        ("x.pcx", bytes([10, 5, 1, 8]) + b"\x00" * 124),
        ("x.fits", b"SIMPLE  =                    T" + b" " * 50),
        ("x.html", b"<html><script>alert(1)</script></html>"),
    ):
        result, detail = upload(name, data)
        check(f"{name} is refused with UnsupportedImageError (HTTP 415)", result == "UnsupportedImageError",
              f"{result}: {detail[:120]}")


def group_d5() -> None:
    print("\nD5  Opt-in formats are off by default")
    if os.environ.get("ALLOWED_INPUT_FORMATS"):
        check("D5 skipped: ALLOWED_INPUT_FORMATS is set in this environment", True)
        return
    for name, data in (
        ("x.jp2", b"\x00\x00\x00\x0cjP  \r\n\x87\n" + b"\x00" * 64),
        ("x.j2k", b"\xff\x4f\xff\x51" + b"\x00" * 64),
        ("x.qoi", b"qoif" + struct.pack(">II", 4, 4) + bytes([3, 0]) + b"\x00" * 32),
        ("x.ppm", b"P6\n4 4\n255\n" + b"\x80" * 48),
    ):
        result, detail = upload(name, data)
        check(f"{name} refused by default", result == "UnsupportedImageError" and "not enabled" in detail,
              f"{result}: {detail}")
    check("JPEG2000 opener is not registered by default", "JPEG2000" not in Image.OPEN)


def group_d6() -> None:
    print("\nD6  Decompression bombs")
    t0 = time.perf_counter()
    result, detail = upload("bomb.png", png_bomb())
    elapsed = time.perf_counter() - t0
    check("400 MP PNG header -> ImageTooLargeError (HTTP 413)", result == "ImageTooLargeError",
          f"{result}: {detail}")
    check("rejected from the header, before decoding (< 1 s)", elapsed < 1.0, f"{elapsed * 1000:.0f} ms")

    result, detail = outcome(lambda: converter._open_with_pillow(
        (TMP / "bomb.png"), ("PNG",), "PNG", load_pixels=True))
    check("_open_with_pillow raises ImageTooLargeError (no NameError)", result == "ImageTooLargeError",
          f"{result}: {detail}")


def group_d7() -> None:
    print("\nD7  No ImageIO (sips) fallback")
    calls: List[List[str]] = []
    real_run = converter.subprocess.run

    def spy(cmd: Any, *a: Any, **kw: Any) -> Any:
        calls.append(list(cmd) if isinstance(cmd, (list, tuple)) else [str(cmd)])
        return real_run(cmd, *a, **kw)

    converter.subprocess.run = spy
    try:
        corrupt = {
            "bad.png": b"\x89PNG\r\n\x1a\n" + b"\xde\xad\xbe\xef" * 32,
            "bad.tiff": b"II*\x00" + b"\xff" * 64,
            "bad.psd": b"8BPS" + b"\x00" * 60,
            "bad.jpg": b"\xff\xd8\xff" + b"\x00" * 61,
        }
        for name, data in corrupt.items():
            result, detail = upload(name, data)
            check(f"corrupt {name} -> ValueError, no path in message", result == "ValueError"
                  and str(TMP) not in detail, f"{result}: {detail}")
    finally:
        converter.subprocess.run = real_run
    sips = [c for c in calls if c and Path(c[0]).name == "sips"]
    check("sips was never invoked for files Pillow rejected", not sips, f"calls={sips}")


def group_d8() -> None:
    print("\nD8  ALLOWED_INPUT_FORMATS")
    parse = converter._parse_allowed_input_kinds
    check("empty -> defaults", parse("") == frozenset(converter.DEFAULT_INPUT_KINDS))
    check("aliases jpg/tif normalised", parse(" JPG , tif ") == frozenset({"jpeg", "tiff"}))
    result, detail = outcome(lambda: parse("png,eps"))
    check("unknown format fails startup", result == "ValueError" and "eps" in detail, f"{result}: {detail}")

    probe = (
        "import sys; sys.path.insert(0, sys.argv[1]); import converter, io; from pathlib import Path; "
        "from PIL import Image; print(','.join(converter.PILLOW_OPENERS)); "
        "p = Path(sys.argv[2]) / 'narrow.jpg'; b = io.BytesIO(); Image.new('RGB', (4, 4)).save(b, 'JPEG'); "
        "p.write_bytes(b.getvalue())\n"
        "try:\n    converter.open_any_image(p, p.parent); print('decoded')\n"
        "except converter.UnsupportedImageError: print('refused')"
    )
    env = {**os.environ, "ALLOWED_INPUT_FORMATS": "png"}
    out = subprocess.run([sys.executable, "-c", probe, str(SERVER), str(TMP)], env=env, capture_output=True,
                         text=True, timeout=60)
    lines = out.stdout.split()
    check("ALLOWED_INPUT_FORMATS=png leaves only PNG (+ internal TIFF) openers",
          bool(lines) and set(lines[0].split(",")) == {"PNG", "TIFF"}, f"stdout={out.stdout!r} {out.stderr[-300:]}")
    check("ALLOWED_INPUT_FORMATS=png refuses JPEG uploads", lines[-1:] == ["refused"], f"stdout={out.stdout!r}")


def group_d9() -> None:
    print("\nD9  HTTP status at /api/uploads/{id}/complete (disposable server)")
    from test_security_critical import Client, Sandbox  # spawns server/app.py with sys.executable

    cases = (
        ("ok.png", pillow_bytes("PNG"), 200),
        ("x.jp2", b"\x00\x00\x00\x0cjP  \r\n\x87\n" + b"\x00" * 64, 415),  # format not enabled
        ("x.eps", b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 8 8\n" + b" " * 64, 415),  # unknown signature
        ("evil.cur", tga_as_cur(), 422),  # allowed kind, undecodable -> never reaches the TGA decoder
        ("bomb.png", png_bomb(), 413),
    )
    with Sandbox(ROOT) as sb:
        client = Client(sb.base)
        for name, data, want in cases:
            st, res, _ = client.upload(name, data)
            check(f"{name} -> HTTP {want}", st == want, f"HTTP {st}: {res.get('error') or res.get('format')}")


GROUPS = (group_d1, group_d2, group_d3, group_d4, group_d5, group_d6, group_d7, group_d8, group_d9)


def main() -> int:
    print(f"ConvertOS decoder allowlist tests -- Python {sys.version.split()[0]}, Pillow {converter.PIL.__version__}")
    print(f"  openers: {', '.join(converter.PILLOW_OPENERS)}")
    t0 = time.perf_counter()
    for group in GROUPS:
        try:
            group()
        except Exception as exc:  # a crashed group is a failure, keep going with the others
            check(f"{group.__name__} completed without harness errors", False, f"{type(exc).__name__}: {exc}")
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed in {time.perf_counter() - t0:.1f}s")
    for name, _, _ in failed:
        print(f"  FAILED: {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())



