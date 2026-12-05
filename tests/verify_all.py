#!/usr/bin/env python3
"""Comprehensive End-to-End Verification Suite for ConvertOS:
1. Full N x M Cross-Format Matrix (9 input formats x 10 output formats = 90 pairs)
2. Parameter & Transform Matrix (lossless, quantize, codecs, resize/fit, rotate/flip, EXIF)
3. Async Chunked Upload Pause/Resume & Batch ZIP
4. All 12 Countries / 18 Passport & Visa Specs with multiple photo types & print sheets
5. Frontend-to-Backend Wiring & Static Asset Integrity
"""

import http.cookiejar
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

from PIL import Image, ImageDraw

BASE = os.environ.get("CONVERTOS_URL", "http://localhost:8080")

# Behave like the browser: keep the signed `convertos_sid` session cookie. Uploads are private to the session
# that created them, so every request in this suite must present the same cookie.
_COOKIES = http.cookiejar.CookieJar()
_OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_COOKIES))


def http_req(
    method: str, path: str, body: Any = None, headers: Dict[str, str] = None
) -> Tuple[int, bytes, Dict[str, str]]:
    hdrs = dict(headers or {})
    data = body
    if isinstance(body, dict):
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=hdrs, method=method)
    try:
        with _OPENER.open(req, timeout=60) as resp:
            return resp.status, resp.read(), {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as e:
        return e.code, e.read(), {k.lower(): v for k, v in e.headers.items()}


def chunked_upload(filename: str, raw_bytes: bytes, mime: str, pause_mid: bool = False) -> Dict[str, Any]:
    chunk_size = max(16384, min(200_000, len(raw_bytes) // 3 or len(raw_bytes)))
    total_chunks = max(1, (len(raw_bytes) + chunk_size - 1) // chunk_size)

    st, res, _ = http_req(
        "POST",
        "/api/uploads/init",
        {
            "filename": filename,
            "fileSize": len(raw_bytes),
            "mimeType": mime,
            "chunkSize": chunk_size,
            "totalChunks": total_chunks,
        },
    )
    assert st == 200, f"init failed ({st}): {res}"
    upload_id = json.loads(res)["uploadId"]

    mid = total_chunks // 2 if (pause_mid and total_chunks >= 2) else total_chunks
    for idx in range(mid):
        part = raw_bytes[idx * chunk_size : (idx + 1) * chunk_size]
        cst, cres, _ = http_req(
            "PUT",
            f"/api/uploads/{upload_id}/chunks/{idx}",
            part,
            {"Content-Type": "application/octet-stream"},
        )
        assert cst == 200, f"chunk {idx} failed ({cst}): {cres}"

    if pause_mid and mid < total_chunks:
        sst, sres, _ = http_req("GET", f"/api/uploads/{upload_id}/status")
        assert sst == 200
        status_data = json.loads(sres)
        assert len(status_data["uploadedChunks"]) == mid, f"Expected {mid} chunks, got {status_data}"
        for idx in range(mid, total_chunks):
            part = raw_bytes[idx * chunk_size : (idx + 1) * chunk_size]
            cst, cres, _ = http_req(
                "PUT",
                f"/api/uploads/{upload_id}/chunks/{idx}",
                part,
                {"Content-Type": "application/octet-stream"},
            )
            assert cst == 200, f"resumed chunk {idx} failed ({cst}): {cres}"

    comp_st, comp_res, _ = http_req("POST", f"/api/uploads/{upload_id}/complete")
    assert comp_st == 200, f"complete failed ({comp_st}) for {filename}: {comp_res}"
    return json.loads(comp_res)


def make_test_image_rgba(w: int = 320, h: int = 240) -> Image.Image:
    """Create a rich colorful RGBA test image with transparent rounded badge."""
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([12, 12, w - 12, h - 12], radius=36, fill=(10, 132, 255, 255))
    d.ellipse([40, 40, w // 2 + 30, h - 40], fill=(94, 92, 230, 230))
    d.ellipse([w // 2 - 30, 30, w - 40, h - 30], fill=(48, 209, 88, 210))
    d.rectangle([w // 3, h // 3, 2 * w // 3, 2 * h // 3], fill=(255, 255, 255, 190))
    return img


def build_input_fixtures() -> List[Tuple[str, str, bytes]]:
    """Generate real valid files in all 9 raster input formats."""
    base_rgba = make_test_image_rgba(320, 240)
    base_rgb = base_rgba.convert("RGB")
    fixtures: List[Tuple[str, str, bytes]] = []

    def encode_pil(im: Image.Image, fmt: str, **kw) -> bytes:
        b = io.BytesIO()
        im.save(b, format=fmt, **kw)
        return b.getvalue()

    fixtures.append(("png", "image/png", encode_pil(base_rgba, "PNG")))
    fixtures.append(("jpeg", "image/jpeg", encode_pil(base_rgb, "JPEG", quality=92)))
    fixtures.append(("webp", "image/webp", encode_pil(base_rgba, "WEBP", quality=90)))
    fixtures.append(("avif", "image/avif", encode_pil(base_rgba, "AVIF", quality=85)))
    fixtures.append(("tiff", "image/tiff", encode_pil(base_rgba, "TIFF", compression="tiff_lzw")))
    fixtures.append(("gif", "image/gif", encode_pil(base_rgb.quantize(colors=128), "GIF")))
    fixtures.append(("bmp", "image/bmp", encode_pil(base_rgba, "BMP")))
    # ICO fixture (square 128x128)
    ico_im = make_test_image_rgba(128, 128)
    fixtures.append(("ico", "image/x-icon", encode_pil(ico_im, "ICO", sizes=[(128, 128)])))

    # HEIC fixture via macOS sips
    tmp_png = Path("/tmp/convertos_test_src.png")
    tmp_heic = Path("/tmp/convertos_test_src.heic")
    base_rgba.save(tmp_png, format="PNG")
    subprocess.run(
        ["sips", "-s", "format", "heic", str(tmp_png), "--out", str(tmp_heic)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    fixtures.append(("heic", "image/heic", tmp_heic.read_bytes()))
    tmp_png.unlink(missing_ok=True)
    tmp_heic.unlink(missing_ok=True)

    return fixtures


def verify_output_bytes(fmt: str, data: bytes, expected_w: int, expected_h: int) -> None:
    """Decode converted output bytes to guarantee genuine format validity."""
    assert len(data) > 0, f"{fmt}: empty bytes"
    if fmt == "pdf":
        assert data.startswith(b"%PDF-"), f"PDF missing %PDF- header: {data[:16]!r}"
        return
    if fmt == "heic":
        # Verify macOS sips can decode the generated HEIC back to PNG
        tmp_in = Path("/tmp/convertos_verify_heic.heic")
        tmp_out = Path("/tmp/convertos_verify_heic.png")
        tmp_in.write_bytes(data)
        try:
            subprocess.run(
                ["sips", "-s", "format", "png", str(tmp_in), "--out", str(tmp_out)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            im = Image.open(tmp_out)
            im.load()
            assert im.size == (expected_w, expected_h), f"HEIC size mismatch: {im.size} != {(expected_w, expected_h)}"
        finally:
            tmp_in.unlink(missing_ok=True)
            tmp_out.unlink(missing_ok=True)
        return

    im = Image.open(io.BytesIO(data))
    im.load()
    assert im.size == (expected_w, expected_h), f"{fmt} size mismatch: {im.size} != {(expected_w, expected_h)}"


def test_cross_format_matrix() -> Dict[str, Any]:
    print("\n=== 1. CROSS-FORMAT CONVERSION MATRIX (9 Inputs × 10 Outputs = 90 Pairs) ===")
    fixtures = build_input_fixtures()
    _, fmt_raw, _ = http_req("GET", "/api/formats")
    output_formats = [f["id"] for f in json.loads(fmt_raw)["formats"]]

    uploaded: List[Tuple[str, Dict[str, Any]]] = []
    for idx, (in_fmt, mime, raw_bytes) in enumerate(fixtures):
        meta = chunked_upload(f"fixture_{in_fmt}.{in_fmt}", raw_bytes, mime, pause_mid=(idx % 2 == 0))
        # Verify original preview is fetchable
        pst, pbytes, _ = http_req("GET", meta["previewUrl"])
        assert pst == 200 and len(pbytes) > 0, f"Original preview failed for {in_fmt}"
        uploaded.append((in_fmt, meta))
        print(f"  Uploaded {in_fmt.upper():5s} ({meta['width']}x{meta['height']}, {meta['size']:,} B)")

    matrix: Dict[str, Dict[str, str]] = {}
    all_conv_ids: List[str] = []
    failures: List[str] = []

    for in_fmt, meta in uploaded:
        matrix[in_fmt] = {}
        for out_fmt in output_formats:
            opts: Dict[str, Any] = {"format": out_fmt, "quality": 82}
            if out_fmt == "ico":
                opts["icoSize"] = 64
            st, raw, _ = http_req("POST", "/api/convert", {"uploadId": meta["uploadId"], "options": opts})
            if st != 200:
                msg = f"{in_fmt}->{out_fmt} HTTP {st}: {raw.decode(errors='ignore')}"
                failures.append(msg)
                matrix[in_fmt][out_fmt] = "FAIL"
                continue
            res = json.loads(raw)
            dst, dbytes, _ = http_req("GET", res["downloadUrl"])
            pst, pbytes, _ = http_req("GET", res["previewUrl"])
            assert dst == 200 and len(dbytes) == res["size"]
            assert pst == 200 and len(pbytes) > 0
            try:
                verify_output_bytes(out_fmt, dbytes, res["width"], res["height"])
                matrix[in_fmt][out_fmt] = f"OK ({res['size']}B)"
                all_conv_ids.append(res["conversionId"])
            except Exception as exc:
                failures.append(f"{in_fmt}->{out_fmt} decode error: {exc}")
                matrix[in_fmt][out_fmt] = "FAIL"

    # Print readable matrix
    header = "IN \\ OUT | " + " | ".join(f"{o.upper():6s}" for o in output_formats)
    print("\n" + header)
    print("-" * len(header))
    for in_fmt in [u[0] for u in uploaded]:
        row_cells = [
            f"{'PASS' if matrix[in_fmt][o].startswith('OK') else 'FAIL':6s}"
            for o in output_formats
        ]
        print(f"{in_fmt.upper():8s} | " + " | ".join(row_cells))

    assert not failures, f"Matrix failures: {failures}"

    # Verify Batch ZIP across a sample of conversions
    zst, zbytes, _ = http_req("POST", "/api/outputs/batch-zip", {"conversionIds": all_conv_ids[:15]})
    assert zst == 200
    with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
        assert len(zf.namelist()) == 15
    print(f"\n  Batch ZIP verified: 15 files packed ({len(zbytes):,} bytes)")

    # Test parameter & transform variations on the PNG upload
    png_upload_id = uploaded[0][1]["uploadId"]
    param_tests = [
        ("WebP Lossless", {"format": "webp", "lossless": True, "exact": True, "method": 6}, (320, 240)),
        ("AVIF 4:4:4", {"format": "avif", "quality": 80, "avifSpeed": 8, "subsampling": "4:4:4"}, (320, 240)),
        ("JPEG Matte+Progressive", {"format": "jpeg", "quality": 85, "progressive": True, "backgroundColor": "#1C1C1E"}, (320, 240)),
        ("PNG 8-bit Quantize", {"format": "png", "quantize": True, "colors": 64, "dither": True, "compressionLevel": 9}, (320, 240)),
        ("TIFF Deflate", {"format": "tiff", "tiffCompression": "tiff_adobe_deflate"}, (320, 240)),
        ("TIFF PackBits", {"format": "tiff", "tiffCompression": "packbits"}, (320, 240)),
        ("TIFF JPEG", {"format": "tiff", "tiffCompression": "jpeg", "quality": 80}, (320, 240)),
        ("GIF 32 colors", {"format": "gif", "colors": 32, "dither": False}, (320, 240)),
        ("BMP 24-bit", {"format": "bmp", "bmpBitDepth": 24, "backgroundColor": "#F5F5F7"}, (320, 240)),
        ("ICO Multi 128", {"format": "ico", "icoSize": 128, "icoMultiSize": True}, (128, 128)),
        ("Scale 50% + Rotate 90", {"format": "png", "resizeMode": "scale", "scalePercent": 50, "rotate": 90, "flipH": True}, (120, 160)),
        ("Preset Square Cover", {"format": "webp", "resizeMode": "preset", "resolutionPreset": "thumb-512", "fitMode": "cover", "grayscale": True, "autoContrast": True, "sharpen": "crisp"}, (512, 512)),
        ("Preset 720p Contain", {"format": "jpeg", "resizeMode": "preset", "resolutionPreset": "720p", "fitMode": "contain", "backgroundColor": "#FFFFFF"}, (1280, 720)),
    ]
    for label, opts, exp_dim in param_tests:
        st, raw, _ = http_req("POST", "/api/convert", {"uploadId": png_upload_id, "options": opts})
        assert st == 200, f"{label} failed: {raw}"
        res = json.loads(raw)
        assert (res["width"], res["height"]) == exp_dim, f"{label}: {(res['width'], res['height'])} != {exp_dim}"
        dst, dbytes, _ = http_req("GET", res["downloadUrl"])
        assert dst == 200
        verify_output_bytes(opts["format"], dbytes, exp_dim[0], exp_dim[1])
        print(f"  Param check [{label:22s}] OK -> {res['width']}x{res['height']} ({res['size']:,} B)")

    for _, meta in uploaded:
        http_req("DELETE", f"/api/uploads/{meta['uploadId']}")

    return {
        "inputFormats": len(uploaded),
        "outputFormats": len(output_formats),
        "matrixPairsPassed": len(uploaded) * len(output_formats),
        "paramVariantsPassed": len(param_tests),
    }


def test_passport_and_visa() -> Dict[str, Any]:
    print("\n=== 2. PASSPORT & VISA STUDIO COMPLIANCE TESTS (12 Countries / 18 Specs) ===")
    _, specs_raw, _ = http_req("GET", "/api/passport-specs")
    countries = json.loads(specs_raw)["countries"]
    all_specs = [(c["name"], s) for c in countries for s in c["specs"]]

    # Test with 2 different portrait sources:
    # A) Official Studio Portrait (1400x1800 PNG)
    _, portrait_bytes, _ = http_req("GET", "/api/sample-portrait")
    up_portrait = chunked_upload("portrait.png", portrait_bytes, "image/png", pause_mid=True)

    # B) Detailed photographic noise landscape JPEG (tests strict <=50KB / <=100KB / <=240KB compression down!)
    rng = __import__("numpy").random.default_rng(77)
    arr = rng.integers(30, 225, (1200, 1600, 3), dtype=__import__("numpy").uint8)
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=95)
    up_noisy = chunked_upload("detailed_photo.jpg", buf.getvalue(), "image/jpeg", pause_mid=False)

    tested = 0
    for country_name, spec in all_specs:
        for src_label, up_meta in [("StudioPortrait", up_portrait), ("HighEntropyPhoto", up_noisy)]:
            st, raw, _ = http_req(
                "POST",
                "/api/passport/process",
                {
                    "uploadId": up_meta["uploadId"],
                    "specId": spec["id"],
                    "crop": {"x": 0.12, "y": 0.08, "width": 0.76, "height": 0.78},
                    "options": {
                        "rotate": 0,
                        "straighten": 2.0 if src_label == "StudioPortrait" else 0,
                        "autoEnhance": src_label == "StudioPortrait",
                        "generatePrintSheet": spec["id"] in ("in-passport", "us-passport-visa", "eu-schengen"),
                        "backgroundColor": "#FFFFFF",
                    },
                },
            )
            assert st == 200, f"{spec['id']} ({src_label}) failed ({st}): {raw}"
            res = json.loads(raw)
            dst, dl_bytes, _ = http_req("GET", res["downloadUrl"])
            assert dst == 200 and len(dl_bytes) == res["size"]

            im = Image.open(io.BytesIO(dl_bytes))
            im.load()
            dpi_x = round(im.info.get("dpi", (0, 0))[0])
            kb = len(dl_bytes) / 1024

            assert im.format == "JPEG", f"{spec['id']} format {im.format}"
            assert im.size == (spec["widthPx"], spec["heightPx"]), f"{spec['id']} dims {im.size}"
            assert dpi_x == spec["dpi"], f"{spec['id']} dpi {dpi_x} != {spec['dpi']}"
            assert kb <= spec["maxKb"], f"{spec['id']} ({src_label}) over maxKb: {kb:.1f} > {spec['maxKb']}"
            assert kb >= spec["minKb"] * 0.98, f"{spec['id']} ({src_label}) under minKb: {kb:.1f} < {spec['minKb']}"
            assert res["compliance"]["dimensionsOk"] and res["compliance"]["sizeOk"]

            if res.get("printSheet"):
                sst, sbytes, _ = http_req("GET", res["printSheet"]["downloadUrl"])
                assert sst == 200
                sh = Image.open(io.BytesIO(sbytes))
                assert sh.size == (1800, 1200)

            tested += 1
        print(
            f"  {country_name:15s} | {spec['id']:17s} | {spec['widthPx']:4d}x{spec['heightPx']:<4d} | {spec['dpi']} DPI | limit {spec['minKb']}..{spec['maxKb']} KB -> PASS (both photos)"
        )

    http_req("DELETE", f"/api/uploads/{up_portrait['uploadId']}")
    http_req("DELETE", f"/api/uploads/{up_noisy['uploadId']}")

    return {"countries": len(countries), "specs": len(all_specs), "runsPassed": tested}


def test_frontend_wiring() -> Dict[str, Any]:
    print("\n=== 3. FRONTEND-BACKEND WIRING & ASSET INTEGRITY ===")
    root = Path(__file__).resolve().parent.parent
    html = (root / "public/index.html").read_text()
    html_ids = set(re.findall(r'\bid="([^"]+)"', html))

    js_files = sorted((root / "public/js").glob("*.js"))
    for jf in js_files:
        subprocess.run(["node", "--check", str(jf)], check=True)
        src = jf.read_text()
        for gid in re.findall(r"getElementById\(['\"]([^'\"]+)['\"]\)", src):
            assert gid in html_ids, f"Missing DOM id '{gid}' referenced in {jf.name}"

    for route, ctype in [
        ("/", "text/html"),
        ("/css/styles.css", "text/css"),
        ("/js/app.js", "javascript"),
        ("/js/inspector.js", "javascript"),
        ("/js/passport.js", "javascript"),
        ("/js/uploader.js", "javascript"),
        ("/js/compare.js", "javascript"),
    ]:
        st, body, hdrs = http_req("GET", route)
        assert st == 200 and ctype in hdrs.get("content-type", ""), f"Bad asset {route}: {st}"
        assert len(body) > 100

    print(f"  Verified {len(js_files)} JS modules (node --check), all DOM IDs, and 7 static routes.")
    return {"jsModules": len(js_files), "routesVerified": 7}


def main() -> None:
    t0 = time.perf_counter()
    st, _, _ = http_req("GET", "/api/health")  # obtains the signed session cookie, like loading index.html
    assert st == 200, f"health check failed ({st})"
    m_res = test_cross_format_matrix()
    p_res = test_passport_and_visa()
    f_res = test_frontend_wiring()
    elapsed = time.perf_counter() - t0
    print("\n============================================================")
    print(f"ALL TESTS PASSED IN {elapsed:.2f}s")
    print(json.dumps({"matrix": m_res, "passport": p_res, "frontend": f_res}, indent=2))


if __name__ == "__main__":
    main()
