#!/usr/bin/env python3
"""ConvertOS Production-Hardened Multi-Threaded HTTP Server (Phase 1).

Architecture:
  - Pluggable StorageAdapter (Local Disk default, AWS S3 / Cloudflare R2 / MinIO via STORAGE_BACKEND=s3)
  - Persistent SQLite metadata store (WAL mode) so Pause/Resume survives restarts
  - Automatic 1-hour privacy TTL sweeper (purges expired uploads, chunks, and outputs)
  - HMAC-SHA256 signed per-browser session cookies (strict cross-user isolation)
  - Magic-byte file signature validation (blocks spoofed scripts/executables)
  - Per-IP sliding-window rate limiter + hardened security headers
  - Full HTTP 206 Byte-Range streaming for resumable downloads
"""

import hmac
import html
import io
import json
import mimetypes
import os
import re
import shutil
import sys
import tempfile
import urllib.parse
import uuid
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    sys.exit(
        f"ConvertOS requires Python {'.'.join(map(str, MIN_PYTHON))}+ (this is {sys.version.split()[0]} at "
        f"{sys.executable}). Use the project venv: .venv/bin/python server/app.py -- see README.md."
    )

SERVER_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SERVER_DIR.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from converter import (
    ALLOWED_INPUT_KINDS,
    HAS_SIPS,
    PILLOW_OPENERS,
    ImageTooLargeError,
    UnsupportedImageError,
    available_input_kinds,
    convert_image,
    generate_sample_png,
    open_any_image,
)
from formats import DEFAULT_OPTIONS, FORMAT_DEFINITIONS, RESOLUTION_PRESETS, SMART_PRESETS
from passport_engine import generate_sample_portrait_png, process_passport_photo
from passport_specs import PASSPORT_COUNTRIES, PASSPORT_SPEC_MAP
from verifier import verify_output_file
from security import (
    ALLOW_IFRAME_EMBED,
    SECURITY_HEADERS,
    RateLimiter,
    SessionManager,
    parse_trusted_proxies,
    resolve_adsense_client_id,
    resolve_client_ip,
    validate_image_magic_bytes,
)
from maintenance import Maintenance, WorkArea
from analytics import AnalyticsStore
from state_store import DEFAULT_RETENTION_SECONDS, StateStore
from storage_adapter import StorageBackend, create_storage_backend
from studio_engine import inspect_image_details, process_batch_compose, process_studio_edit

PUBLIC_DIR = PROJECT_ROOT / "public"
DATA_ROOT = PROJECT_ROOT / ".convertos-data"
WORK_TMP_DIR = DATA_ROOT / "work"  # re-pointed at this process's own locked work dir by init_runtime()

PORT = int(os.environ.get("PORT", "8080"))
MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB strict upload limit
MAX_CHUNK_BYTES = 8 * 1024 * 1024  # largest single chunk PUT (the browser uploader uses <= 1 MB)
MAX_TOTAL_CHUNKS = 4096  # bounds per-upload DB rows / chunk files / /complete work
MAX_JSON_BODY_BYTES = 1024 * 1024  # JSON API request bodies
SOCKET_TIMEOUT_SECONDS = int(os.environ.get("SOCKET_TIMEOUT_SECONDS", "120"))
SWEEP_INTERVAL_SECONDS = int(os.environ.get("SWEEP_INTERVAL_SECONDS", "60"))
# Unreferenced stored objects / chunk sets older than this are removed by the maintenance sweep.
ORPHAN_GRACE_SECONDS = max(60, int(os.environ.get("ORPHAN_GRACE_SECONDS", "900")))
# Comma-separated IPs/CIDRs of reverse proxies whose X-Forwarded-For may be trusted (default: none).
TRUSTED_PROXIES = parse_trusted_proxies(os.environ.get("TRUSTED_PROXIES", ""))
# Bearer token for GET /api/metrics; the endpoint is disabled (404) when unset.
METRICS_TOKEN = os.environ.get("METRICS_TOKEN", "").strip()
# Optional Google AdSense & Search Console configuration (set on Render when ready)
ADSENSE_CLIENT_ID = resolve_adsense_client_id()
_raw_slot = os.environ.get("ADSENSE_SLOT_ID", "").strip()
ADSENSE_SLOT_ID = _raw_slot if re.fullmatch(r"\d{6,20}", _raw_slot) else ""
GOOGLE_SITE_VERIFICATION = os.environ.get("GOOGLE_SITE_VERIFICATION", "").strip()[:128]
PUBLIC_CANONICAL_ORIGIN = os.environ.get("PUBLIC_CANONICAL_ORIGIN", "https://visapassportimage.com").rstrip("/")

# Every upload / conversion id is a server-generated UUID4. Routes accept nothing else, so values such as
# ".", "..", "%2e%2e" or "a/b" can never reach the storage layer.
ID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"

# Stored uploads get an extension chosen from the *sniffed* file signature -- never from the user's filename,
# which previously let "x.html" / "x.js" image polyglots be served back as text/html or JavaScript.
CANONICAL_EXT = {
    "png": ".png", "jpeg": ".jpg", "gif": ".gif", "webp": ".webp", "avif": ".avif", "bmp": ".bmp",
    "tiff": ".tiff", "ico": ".ico", "heic": ".heic", "psd": ".psd", "jp2": ".jp2", "qoi": ".qoi", "ppm": ".ppm",
}
# The only Content-Types user-supplied bytes are ever served inline with; anything else is forced to download.
INLINE_IMAGE_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
    ".avif": "image/avif", ".bmp": "image/bmp", ".ico": "image/x-icon", ".tif": "image/tiff", ".tiff": "image/tiff",
    ".heic": "image/heic",
}
USER_CONTENT_CSP = "sandbox"  # second, stricter CSP for stored user files (defence in depth)


class BodyError(Exception):
    """Request body is missing, malformed, oversized or truncated."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message

mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/avif", ".avif")
mimetypes.add_type("image/heic", ".heic")
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("application/xml", ".xml")
mimetypes.add_type("text/plain", ".txt")

SEO_COUNTRY_ROUTES: Dict[str, Dict[str, str]] = {
    "/us-ds160-visa-photo": {
        "preset": "US:us-passport-visa",
        "title": "US DS-160 & Passport Photo Maker (2×2 in, 600×600 px, ≤240 KB) | VisaPassportImage",
        "description": "Free online US DS-160 visa & US passport photo maker. Exact 2×2 inch (600×600 px), 300 DPI, 20–240 KB CEAC compliant, white background changer, 4×6 print sheet & Quality Gate verified — no watermarks.",
        "name": "US DS-160 & Passport Photo (2×2 in, ≤240 KB)",
    },
    "/india-passport-photo": {
        "preset": "IN:in-passport",
        "title": "Indian Passport Photo Maker (35×45 mm, 630×810 px, Passport Seva) | VisaPassportImage",
        "description": "Create Passport Seva & MEA compliant Indian passport photos online free. Exact 35×45 mm (630×810 px), 300 DPI, plain white background changer, biometric eye-line guide & 4×6 printable sheet.",
        "name": "Indian Passport Seva Photo (35×45 mm, 630×810 px)",
    },
    "/pan-upsc-50kb-photo": {
        "preset": "IN:in-govt-50kb",
        "title": "PAN Card, UPSC & SSC Photo Maker Under 50 KB (35×45 mm) | VisaPassportImage",
        "description": "Free online PAN card, NSDL, UPSC & SSC photo resizer and compressor strictly under 50 KB (10–50 KB, 413×531 px, 300 DPI). Verified output certificate, EXIF stripped & zero watermarks.",
        "name": "India PAN / UPSC / SSC Photo (≤50 KB Strict)",
    },
    "/uk-passport-photo": {
        "preset": "UK:uk-passport-visa",
        "title": "UK Passport & GOV.UK Visa Photo Maker (600×750 px, 35×45 mm) | VisaPassportImage",
        "description": "Make GOV.UK compliant UK passport and visa digital photos online free. Exact 600×750 px (35×45 mm), 300 DPI, light grey or cream background changer & verified file compliance.",
        "name": "UK GOV.UK Passport & Visa Photo (600×750 px)",
    },
    "/schengen-visa-photo": {
        "preset": "EU:eu-schengen",
        "title": "Schengen Visa & EU Passport Photo Maker (35×45 mm ICAO) | VisaPassportImage",
        "description": "Free ICAO compliant Schengen visa photo maker for VFS, France, Germany, Italy & Spain. Exact 35×45 mm (413×531 px), 300 DPI, light grey/white backdrop & 4×6 printable sheet.",
        "name": "Schengen Visa ICAO Photo (35×45 mm)",
    },
    "/canada-ircc-photo": {
        "preset": "CA:ca-ircc-visa",
        "title": "Canada IRCC Visa & PR Digital Photo Maker (420×540 px, 60–240 KB) | VisaPassportImage",
        "description": "Create Canada IRCC digital visa & PR photos online free. Exact 420×540 px (35×45 mm), strict 60–240 KB size compliance, white background changer & Quality Gate verification.",
        "name": "Canada IRCC Digital Visa & PR Photo (60–240 KB)",
    },
    "/australia-visa-photo": {
        "preset": "AU:au-passport-visa",
        "title": "Australia Passport & ImmiAccount Visa Photo Maker (35×45 mm) | VisaPassportImage",
        "description": "Free online Australia passport & ImmiAccount digital photo maker. Exact 35×45 mm (413×531 px), 300 DPI, plain white/light grey backdrop & Quality Gate verified JPEG.",
        "name": "Australia ImmiAccount & Passport Photo (35×45 mm)",
    },
    "/uae-visa-photo": {
        "preset": "AE:ae-visa",
        "title": "UAE Dubai Visa & Emirates ID Photo Maker (43×55 mm, 508×650 px) | VisaPassportImage",
        "description": "Create ICP & GDRFA Dubai compliant UAE visa & Emirates ID photos online free. Exact 43×55 mm (508×650 px), 300 DPI, pure white background changer & ≤300 KB compliance.",
        "name": "UAE Visa & Emirates ID Photo (43×55 mm)",
    },
}

SEO_TOOL_ROUTES: Dict[str, Dict[str, str]] = {
    "/verify": {
        "title": "Verify Passport & Visa Photo Online Free · Instant Compliance Audit | VisaPassportImage",
        "description": "Upload any WhatsApp, camera, or exported photo to verify exact pixels, DPI, KB cap, magic-byte format, and EXIF privacy against 12 country embassy specs or custom rules, then Auto-Fix in 1 click.",
        "name": "Verify Passport & Visa Photo Compliance",
    },
    "/converter": {
        "title": "Free Image Resizer, Exact-KB Compressor & Format Converter | VisaPassportImage",
        "description": "Resize images to exact dimensions, compress to target KB (20 KB, 50 KB, 240 KB), convert WebP/AVIF/JPG/PNG/HEIC/PDF, or merge multiple scans into a PDF — Quality Gate verified, no watermarks.",
        "name": "Resize, Exact-KB Compress & Convert Images",
    },
    "/studio": {
        "title": "Free Online Studio Image Editor · Crop, Remove Backdrop & Redact | VisaPassportImage",
        "description": "Crop exact aspect ratios, replace solid backgrounds with any color, blur/pixelate sensitive ID numbers, add watermarks, and inspect EXIF metadata free with 1-hour auto-deletion.",
        "name": "Studio Image Editor",
    },
}


def _render_seo_html(filepath: Path, canonical_path: str = "/") -> bytes:
    """Render an HTML page with route canonical link, country/tool SEO tags, JSON-LD, and optional AdSense tags."""
    raw = filepath.read_text(encoding="utf-8")
    canon_url = f"{PUBLIC_CANONICAL_ORIGIN}{canonical_path}"
    raw = raw.replace(
        f'<link rel="canonical" href="https://visapassportimage.com/" />',
        f'<link rel="canonical" href="{html.escape(canon_url, quote=True)}" />',
    )
    raw = raw.replace(
        f'<meta property="og:url" content="https://visapassportimage.com/" />',
        f'<meta property="og:url" content="{html.escape(canon_url, quote=True)}" />',
    )

    route_meta = SEO_COUNTRY_ROUTES.get(canonical_path) or SEO_TOOL_ROUTES.get(canonical_path)
    head_parts = []
    if route_meta and filepath.name == "index.html":
        t_esc = html.escape(route_meta["title"], quote=True)
        d_esc = html.escape(route_meta["description"], quote=True)
        raw = re.sub(r"<title>.*?</title>", f"<title>{t_esc}</title>", raw, count=1, flags=re.S)
        raw = re.sub(
            r'<meta name="description" content="[^"]*" />',
            f'<meta name="description" content="{d_esc}" />',
            raw,
            count=1,
        )
        raw = re.sub(
            r'<meta property="og:title" content="[^"]*" />',
            f'<meta property="og:title" content="{t_esc}" />',
            raw,
            count=1,
        )
        raw = re.sub(
            r'<meta property="og:description" content="[^"]*" />',
            f'<meta property="og:description" content="{d_esc}" />',
            raw,
            count=1,
        )
        raw = re.sub(
            r'<meta name="twitter:title" content="[^"]*" />',
            f'<meta name="twitter:title" content="{t_esc}" />',
            raw,
            count=1,
        )
        raw = re.sub(
            r'<meta name="twitter:description" content="[^"]*" />',
            f'<meta name="twitter:description" content="{d_esc}" />',
            raw,
            count=1,
        )
        if route_meta.get("preset"):
            head_parts.append(
                f'<meta name="vpi-preset" content="{html.escape(route_meta["preset"], quote=True)}" />'
            )
            page_ld = {
                "@context": "https://schema.org",
                "@graph": [
                    {
                        "@type": "BreadcrumbList",
                        "itemListElement": [
                            {"@type": "ListItem", "position": 1, "name": "VisaPassportImage", "item": f"{PUBLIC_CANONICAL_ORIGIN}/"},
                            {"@type": "ListItem", "position": 2, "name": route_meta["name"], "item": canon_url},
                        ],
                    },
                    {
                        "@type": "HowTo",
                        "name": f"How to create a {route_meta['name']} online",
                        "description": route_meta["description"],
                        "step": [
                            {"@type": "HowToStep", "name": "Upload portrait photo", "text": "Upload a front-facing portrait photo from your phone or computer."},
                            {"@type": "HowToStep", "name": "Align with biometric guide", "text": "Center eyes and head inside the biometric oval and optionally switch the background color to pure white or off-white."},
                            {"@type": "HowToStep", "name": "Verify & download", "text": "Generate your Quality Gate verified JPEG (plus optional 4x6 printable sheet) with zero watermarks."},
                        ],
                    },
                ],
            }
            head_parts.append(f'<script type="application/ld+json">{json.dumps(page_ld, ensure_ascii=False)}</script>')

    if GOOGLE_SITE_VERIFICATION:
        head_parts.append(
            f'<meta name="google-site-verification" content="{html.escape(GOOGLE_SITE_VERIFICATION, quote=True)}" />'
        )
    if ADSENSE_CLIENT_ID:
        cid_esc = html.escape(ADSENSE_CLIENT_ID, quote=True)
        head_parts.append(f'<meta name="google-adsense-account" content="{cid_esc}" />')
        head_parts.append(
            f'<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={cid_esc}" crossorigin="anonymous"></script>'
        )
    raw = raw.replace("<!--HEAD_INJECT-->", "\n  ".join(head_parts))

    if ADSENSE_CLIENT_ID and ADSENSE_SLOT_ID:
        slot_html = (
            '<aside class="ad-slot-shell" aria-label="Advertisement">\n'
            '    <span class="ad-slot-label">Advertisement</span>\n'
            f'    <ins class="adsbygoogle" style="display:block" data-ad-client="{html.escape(ADSENSE_CLIENT_ID, quote=True)}" '
            f'data-ad-slot="{html.escape(ADSENSE_SLOT_ID, quote=True)}" data-ad-format="horizontal" data-full-width-responsive="true"></ins>\n'
            '    <script src="/js/adsense.js" defer></script>\n'
            '  </aside>'
        )
    else:
        slot_html = ""
    raw = raw.replace("<!--ADSENSE_BANNER_SLOT-->", slot_html)
    return raw.encode("utf-8")


# Singletons initialized in init_runtime()
storage: StorageBackend
state: StateStore
sessions: SessionManager
rate_limiter: RateLimiter
work_area: WorkArea
maintenance: Maintenance
analytics: AnalyticsStore


def init_runtime() -> None:
    global storage, state, sessions, rate_limiter, work_area, maintenance, analytics, WORK_TMP_DIR
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    storage = create_storage_backend(DATA_ROOT)
    state = StateStore(DATA_ROOT / "convertos.db", retention_seconds=DEFAULT_RETENTION_SECONDS)
    sessions = SessionManager(DATA_ROOT / ".secret")
    rate_limiter = RateLimiter()
    analytics = AnalyticsStore(state.conn, state.lock, sessions._secret)
    # Per-process scratch dir held under an flock: crashed processes' temp files are detectable & reclaimable
    work_area = WorkArea(DATA_ROOT / "work")
    WORK_TMP_DIR = work_area.dir
    maintenance = Maintenance(
        DATA_ROOT,
        storage,
        state,
        work_area,
        retention_seconds=state.retention_seconds,
        orphan_grace_seconds=ORPHAN_GRACE_SECONDS,
    )
    # Sweep anything that expired or was orphaned while the server was down, then keep sweeping periodically
    state.purge_expired(storage)
    maintenance.run()
    state.start_sweeper(storage, interval_sec=SWEEP_INTERVAL_SECONDS, extra_tasks=[maintenance.run])


def _persist_output_record(
    result: Dict[str, Any],
    upload_id: str,
    owner_sid: str,
) -> None:
    """Persist converted output + optional sidecar preview into StorageBackend & SQLite."""
    cid = result["conversionId"]
    out_local = Path(result["outputPath"])
    prev_local = Path(result["previewPath"])

    out_key = f"outputs/{cid}/{result['outputName']}"
    storage.put_object(out_key, out_local, content_type=result["mimeType"])

    if prev_local.resolve() == out_local.resolve():
        prev_key = out_key
    else:
        prev_key = f"outputs/{cid}/preview.png"
        storage.put_object(prev_key, prev_local, content_type="image/png")

    state.save_conversion(
        conversion_id=cid,
        upload_id=upload_id,
        owner_sid=owner_sid,
        output_name=result["outputName"],
        storage_key=out_key,
        preview_key=prev_key,
        fmt=result["format"],
        mime_type=result["mimeType"],
        size=int(result["size"]),
        width=int(result["width"]),
        height=int(result["height"]),
        duration_ms=int(result.get("durationMs", 1)),
    )

    # Clean up ephemeral staging work dir
    shutil.rmtree(out_local.parent, ignore_errors=True)


class ConvertOSHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = SOCKET_TIMEOUT_SECONDS  # stalled sockets / half-sent bodies cannot pin a worker thread forever

    def parse_request(self) -> bool:
        # Per-request state (one handler instance serves every request on a keep-alive connection)
        self._body_consumed = False
        self._cached_body: Optional[bytes] = None
        self._cached_json: Optional[Dict[str, Any]] = None
        return super().parse_request()

    def log_message(self, fmt: str, *args: Any) -> None:
        try:
            sys.stdout.write(f"[ConvertOS] {self.address_string()} - {fmt % args}\n")
            sys.stdout.flush()
        except OSError:
            pass

    def send_error(self, code: int, message: Optional[str] = None, explain: Optional[str] = None) -> None:
        """Framework-generated errors (malformed request line, unsupported method, oversized URI/headers, bad
        HTTP version) get the same security headers as every other response and a JSON body, not stdlib HTML."""
        try:
            short, long_msg = self.responses[code]
        except KeyError:
            short, long_msg = "Error", "Error"
        message = message or short
        self.log_error("code %d, message %s", code, message)
        if getattr(self, "request_version", "") in ("", "HTTP/0.9"):
            # The request line was unparseable: answer with a real status line + headers, not a bare 0.9 body
            self.request_version = "HTTP/1.0"
        body = json.dumps({"error": message, "detail": explain or long_msg}).encode("utf-8")
        self.send_response(code, short)
        self._write_security_headers()
        self.send_header("Connection", "close")
        no_body = code < 200 or code in (HTTPStatus.NO_CONTENT, HTTPStatus.RESET_CONTENT, HTTPStatus.NOT_MODIFIED)
        if no_body or getattr(self, "command", None) == "HEAD":
            self.send_header("Content-Length", "0" if no_body else str(len(body)))
            self.end_headers()
            return
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _client_ip(self) -> str:
        peer = self.client_address[0] if self.client_address else "unknown"
        headers = getattr(self, "headers", None)
        return resolve_client_ip(peer, headers.get("X-Forwarded-For") if headers else None, TRUSTED_PROXIES)

    def _has_unread_body(self) -> bool:
        headers = getattr(self, "headers", None)
        if headers is None or getattr(self, "_body_consumed", True):
            return False
        if headers.get("Transfer-Encoding"):
            return True
        try:
            return int(headers.get("Content-Length") or 0) > 0
        except ValueError:
            return True

    def _check_rate_limit(self, bucket: str) -> bool:
        allowed, retry_after = rate_limiter.check(self._client_ip(), bucket=bucket)
        if not allowed:
            state.stats["rateLimitRejections"] += 1
            body = json.dumps(
                {"error": "Too many requests. Please slow down briefly.", "retryAfter": retry_after}
            ).encode("utf-8")
            self.send_response(HTTPStatus.TOO_MANY_REQUESTS)
            self._write_security_headers()
            self.send_header("Retry-After", str(retry_after))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return False
        return True

    def _issue_session(self) -> Tuple[str, str, str]:
        """Mint a new signed session. Returns (sid, token, Set-Cookie header value)."""
        new_sid, token = sessions.create_token()
        is_https = self.headers.get("X-Forwarded-Proto", "").lower() == "https"
        return new_sid, token, sessions.build_set_cookie_header(
            token, secure=is_https, cross_site=ALLOW_IFRAME_EMBED
        )

    def _resolve_caller_session(self, issue_if_missing: bool = False) -> Tuple[Optional[str], Optional[str]]:
        """Returns (verified_sid, new_set_cookie_header_if_issued)."""
        sid, _had_invalid = sessions.extract_session(self.headers)
        if sid:
            return sid, None
        if issue_if_missing:
            new_sid, _token, set_cookie = self._issue_session()
            return new_sid, set_cookie
        return None, None

    def _write_security_headers(self, set_cookie: Optional[str] = None) -> None:
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        if set_cookie:
            self.send_header("Set-Cookie", set_cookie)
        if self._has_unread_body():
            # Answering before the request body was read (auth/validation failure): the unread bytes would be
            # parsed as the next request on this keep-alive connection, so close it instead.
            self.send_header("Connection", "close")
            self.close_connection = True

    def _send_json(
        self,
        status: int,
        payload: Any,
        set_cookie: Optional[str] = None,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self._write_security_headers(set_cookie=set_cookie)
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        download_name: Optional[str] = None,
        cache_control: str = "no-store",
        set_cookie: Optional[str] = None,
        head_only: bool = False,
    ) -> None:
        self.send_response(status)
        self._write_security_headers(set_cookie=set_cookie)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache_control)
        if download_name:
            safe_disp = download_name.replace('"', "")
            self.send_header("Content-Disposition", f'attachment; filename="{safe_disp}"')
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def _send_static_file(
        self,
        filepath: Path,
        content_type: Optional[str] = None,
        cache_control: str = "no-cache",
        set_cookie: Optional[str] = None,
    ) -> None:
        if not filepath.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "File not found."})
            return
        ctype = content_type or mimetypes.guess_type(str(filepath))[0] or "application/octet-stream"
        size = filepath.stat().st_size
        self.send_response(HTTPStatus.OK)
        self._write_security_headers(set_cookie=set_cookie)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", cache_control)
        self.end_headers()
        with open(filepath, "rb") as f:
            shutil.copyfileobj(f, self.wfile, length=65536)

    def _send_stored_object(
        self,
        storage_key: str,
        content_type: str,
        download_name: Optional[str] = None,
        cache_control: str = "no-store",
        head_only: bool = False,
    ) -> None:
        total_size = storage.get_size(storage_key)
        if total_size is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Stored file not found or expired."})
            return

        range_header = self.headers.get("Range")
        start = 0
        end = total_size - 1
        status = HTTPStatus.OK

        if range_header and total_size > 0:
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
            if m:
                start_s, end_s = m.group(1), m.group(2)
                if start_s == "" and end_s != "":
                    suffix = int(end_s)
                    start = max(0, total_size - suffix)
                    end = total_size - 1
                else:
                    start = int(start_s) if start_s else 0
                    end = int(end_s) if end_s else total_size - 1
                    end = min(end, total_size - 1)

                if start < 0 or start >= total_size or start > end:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self._write_security_headers()
                    self.send_header("Content-Range", f"bytes */{total_size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = HTTPStatus.PARTIAL_CONTENT

        content_length = max(0, end - start + 1) if total_size > 0 else 0
        self.send_response(status)
        self._write_security_headers()
        self.send_header("Content-Security-Policy", USER_CONTENT_CSP)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(content_length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", cache_control)
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
        if download_name:
            safe_disp = download_name.replace('"', "")
            self.send_header("Content-Disposition", f'attachment; filename="{safe_disp}"')
        self.end_headers()

        if head_only or content_length == 0:
            return

        for buf in storage.iter_range(storage_key, start, end, chunk_size=65536):
            self.wfile.write(buf)

    def _send_user_preview(self, storage_key: str, fallback_name: str) -> None:
        """Serve a stored user image inline ONLY when its server-chosen extension is an allow-listed raster type.
        Anything else (e.g. keys created by older versions from user filenames like .html/.js/.svg) is forced
        to download as opaque bytes, so uploaded content can never execute in this origin."""
        ctype = INLINE_IMAGE_TYPES.get(Path(storage_key).suffix.lower())
        if ctype:
            self._send_stored_object(storage_key, content_type=ctype, cache_control="private, max-age=1800")
        else:
            self._send_stored_object(
                storage_key,
                content_type="application/octet-stream",
                download_name=fallback_name,
                cache_control="private, max-age=1800",
            )

    def _read_body(self, max_bytes: int) -> bytes:
        """Read exactly Content-Length bytes (once per request). Raises BodyError on oversize or truncation,
        so a client that disconnects mid-chunk can never get a partial body stored as if it were complete."""
        if self._cached_body is not None:
            return self._cached_body
        if self.headers.get("Transfer-Encoding"):
            raise BodyError(HTTPStatus.LENGTH_REQUIRED, "Chunked request bodies are not supported; send Content-Length.")
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            raise BodyError(HTTPStatus.BAD_REQUEST, "Invalid Content-Length header.")
        if length < 0:
            raise BodyError(HTTPStatus.BAD_REQUEST, "Invalid Content-Length header.")
        if length > max_bytes:
            raise BodyError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, f"Request body exceeds the {max_bytes:,}-byte limit.")
        data = self.rfile.read(length) if length else b""
        self._body_consumed = True
        if len(data) != length:
            self.close_connection = True
            raise BodyError(
                HTTPStatus.BAD_REQUEST, f"Incomplete request body: received {len(data):,} of {length:,} bytes."
            )
        self._cached_body = data
        return data

    def _read_json(self) -> Dict[str, Any]:
        if self._cached_json is not None:
            return self._cached_json
        raw = self._read_body(MAX_JSON_BODY_BYTES)
        if not raw:
            self._cached_json = {}
            return self._cached_json
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise BodyError(HTTPStatus.BAD_REQUEST, "Malformed JSON request body.")
        if not isinstance(parsed, dict):
            raise BodyError(HTTPStatus.BAD_REQUEST, "JSON request body must be an object.")
        self._cached_json = parsed
        return parsed

    def _check_ownership(self, owner_sid: str, caller_sid: Optional[str]) -> bool:
        if sessions.can_access(owner_sid, caller_sid):
            return True
        state.stats["authRejections"] += 1
        self._send_json(
            HTTPStatus.FORBIDDEN,
            {"error": "Access denied: this photo belongs to another private session."},
        )
        return False

    def _require_metrics_auth(self) -> bool:
        if not METRICS_TOKEN:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
            return False
        auth = self.headers.get("Authorization", "")
        supplied = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        if not supplied or not hmac.compare_digest(supplied.encode("utf-8"), METRICS_TOKEN.encode("utf-8")):
            state.stats["authRejections"] += 1
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"error": "Metrics require a valid bearer token."},
                extra_headers={"WWW-Authenticate": 'Bearer realm="convertos-metrics"'},
            )
            return False
        return True

    def _track(
        self,
        event_type: str,
        section: str = "portal",
        operation: str = "",
        target_format: str = "",
        country_code: str = "",
        status: str = "ok",
        duration_ms: int = 0,
        meta: Optional[Dict[str, Any]] = None,
        sid: Optional[str] = None,
    ) -> None:
        try:
            caller_sid = sid
            if caller_sid is None:
                caller_sid, _ = self._resolve_caller_session(issue_if_missing=False)
            vid = analytics.hash_visitor(caller_sid, self._client_ip())
            analytics.record_event(
                visitor_id=vid,
                event_type=event_type,
                section=section,
                operation=operation,
                target_format=target_format,
                country_code=country_code,
                status=status,
                duration_ms=duration_ms,
                meta=meta,
            )
        except Exception:
            pass

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self._write_security_headers()
        self.send_header("Allow", "GET, HEAD, POST, PUT, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _health_payload(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "engine": "Pillow + macOS CoreGraphics" if HAS_SIPS else "Pillow",
            "storageBackend": storage.name,
            "persistence": "sqlite-wal",
            "analyticsPersistence": analytics.backend,
            "retentionMinutes": max(1, state.retention_seconds // 60),
            "sessionIsolation": True,
            "magicByteValidation": True,
            "maxUploadBytes": MAX_UPLOAD_BYTES,
            "maxUploadMb": MAX_UPLOAD_BYTES // (1024 * 1024),
            "resumableUpload": True,
            "resumableDownload": True,
            "heicSupported": HAS_SIPS,
            "inputFormats": list(available_input_kinds()),
            "formats": [f["id"] for f in FORMAT_DEFINITIONS],
        }

    def do_HEAD(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/api/health":
            body = json.dumps(self._health_payload()).encode("utf-8")
            self._send_bytes(HTTPStatus.OK, body, "application/json; charset=utf-8", cache_control="no-store", head_only=True)
            return
        m = re.fullmatch(rf"/api/outputs/({ID})/download", path)
        if m:
            conv_id = m.group(1)
            caller_sid, _ = self._resolve_caller_session(issue_if_missing=False)
            rec = state.get_conversion(conv_id)
            if not rec:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Converted file not found."})
                return
            if not self._check_ownership(rec["ownerSid"], caller_sid):
                return
            self._send_stored_object(
                rec["storageKey"],
                content_type=rec["mimeType"],
                download_name=rec["outputName"],
                cache_control="no-store",
                head_only=True,
            )
            return

        if path == "/ads.txt":
            if ADSENSE_CLIENT_ID:
                pub_id = ADSENSE_CLIENT_ID.removeprefix("ca-")
                body = f"google.com, {pub_id}, DIRECT, f08c47fec0942fa0\n".encode("utf-8")
                self._send_bytes(HTTPStatus.OK, body, "text/plain; charset=utf-8", cache_control="public, max-age=3600", head_only=True)
                return
            self.send_response(HTTPStatus.NOT_FOUND)
            self._write_security_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if re.fullmatch(r"/google[0-9a-fA-F]+\.html", path):
            fp = (PUBLIC_DIR / path.lstrip("/")).resolve()
            if str(fp).startswith(str(PUBLIC_DIR.resolve())) and fp.is_file():
                self._send_bytes(HTTPStatus.OK, fp.read_bytes(), "text/html; charset=utf-8", cache_control="no-cache", head_only=True)
                return

        if path in ("/", "", "/passport", "/studio", "/converter", "/verify", "/privacy", "/terms", "/robots.txt", "/sitemap.xml", "/llms.txt", "/og-image.png") or path in SEO_COUNTRY_ROUTES:
            if path in ("/privacy", "/terms"):
                html_file = PUBLIC_DIR / f"{path.lstrip('/')}.html"
                body = _render_seo_html(html_file, canonical_path=path)
                self._send_bytes(HTTPStatus.OK, body, "text/html; charset=utf-8", cache_control="no-cache", head_only=True)
            elif path in ("/robots.txt", "/sitemap.xml", "/llms.txt", "/og-image.png"):
                fp = PUBLIC_DIR / path.lstrip("/")
                ctype = mimetypes.guess_type(str(fp))[0] or "application/octet-stream"
                if path in ("/robots.txt", "/llms.txt"):
                    ctype = "text/plain; charset=utf-8"
                self._send_bytes(HTTPStatus.OK, fp.read_bytes(), ctype, cache_control="public, max-age=3600", head_only=True)
            else:
                canon = "/" if path in ("/", "") else path
                body = _render_seo_html(PUBLIC_DIR / "index.html", canonical_path=canon)
                self._send_bytes(HTTPStatus.OK, body, "text/html; charset=utf-8", cache_control="no-cache", head_only=True)
            return

        self.send_response(HTTPStatus.NOT_FOUND)
        self._write_security_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path.startswith("/api/") and not self._check_rate_limit("general"):
            return

        if path == "/api/health":
            _, set_cookie = self._resolve_caller_session(issue_if_missing=True)
            self._send_json(HTTPStatus.OK, self._health_payload(), set_cookie=set_cookie)
            return

        if path == "/api/metrics":
            if not self._require_metrics_auth():
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "storageBackend": storage.name,
                    "analyticsBackend": analytics.backend,
                    **state.get_metrics(),
                    "analytics": analytics.get_summary(days=30)["users"],
                },
            )
            return

        if path == "/api/analytics/summary":
            if not self._require_metrics_auth():
                return
            try:
                days = int((query.get("days") or ["30"])[0])
            except ValueError:
                days = 30
            self._send_json(HTTPStatus.OK, analytics.get_summary(days=days))
            return

        if path == "/api/analytics/export.csv":
            if not self._require_metrics_auth():
                return
            try:
                days = int((query.get("days") or ["30"])[0])
            except ValueError:
                days = 30
            csv_text = analytics.export_csv(days=days)
            self._send_bytes(
                HTTPStatus.OK,
                csv_text.encode("utf-8"),
                content_type="text/csv; charset=utf-8",
                download_name=f"visapassportimage-analytics-{days}d.csv",
            )
            return

        if path == "/api/formats":
            formats = [f for f in FORMAT_DEFINITIONS if f["id"] != "heic" or HAS_SIPS]
            presets = [p for p in SMART_PRESETS if p["patch"].get("format") != "heic" or HAS_SIPS]
            self._send_json(
                HTTPStatus.OK,
                {
                    "formats": formats,
                    "resolutionPresets": RESOLUTION_PRESETS,
                    "smartPresets": presets,
                    "defaultOptions": DEFAULT_OPTIONS,
                },
            )
            return

        if path == "/api/passport-specs":
            self._send_json(HTTPStatus.OK, {"countries": PASSPORT_COUNTRIES})
            return

        if path == "/api/sample-portrait":
            try:
                data, filename = generate_sample_portrait_png()
                self.send_response(HTTPStatus.OK)
                self._write_security_headers()
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Sample-Filename", filename)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            return

        if path == "/api/sample-image":
            variant = (query.get("variant") or ["aurora"])[0]
            try:
                data, filename = generate_sample_png(variant)
                self.send_response(HTTPStatus.OK)
                self._write_security_headers()
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("X-Sample-Filename", filename)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            return

        caller_sid, _ = self._resolve_caller_session(issue_if_missing=False)

        # GET /api/uploads/<id>/status
        m = re.fullmatch(rf"/api/uploads/({ID})/status", path)
        if m:
            upload_id = m.group(1)
            session = state.get_upload(upload_id)
            if not session:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Upload session not found."})
                return
            if not self._check_ownership(session["ownerSid"], caller_sid):
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "uploadId": upload_id,
                    "status": session["status"],
                    "totalChunks": session["totalChunks"],
                    "uploadedChunks": session["uploadedChunksList"],
                    "bytesReceived": session["bytesReceived"],
                    "fileSize": session["fileSize"],
                },
            )
            return

        # GET /api/uploads/<id>/preview
        m = re.fullmatch(rf"/api/uploads/({ID})/preview", path)
        if m:
            upload_id = m.group(1)
            session = state.get_upload(upload_id)
            if not session or not session.get("previewKey"):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Preview not available."})
                return
            if not self._check_ownership(session["ownerSid"], caller_sid):
                return
            self._send_user_preview(session["previewKey"], fallback_name=f"{upload_id}.bin")
            return

        # GET /api/uploads/<id>/inspect
        m = re.fullmatch(rf"/api/uploads/({ID})/inspect", path)
        if m:
            upload_id = m.group(1)
            session = state.get_upload(upload_id)
            if not session or session.get("status") != "completed" or not session.get("storageKey"):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Completed upload not found."})
                return
            if not self._check_ownership(session["ownerSid"], caller_sid):
                return
            work_dir = Path(tempfile.mkdtemp(prefix="inspect_", dir=WORK_TMP_DIR))
            try:
                local_src = storage.ensure_local(session["storageKey"], work_dir / Path(session["storageKey"]).name)
                details = inspect_image_details(local_src, work_dir)
                self._send_json(HTTPStatus.OK, details)
            except ImageTooLargeError as exc:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(exc)})
            except UnsupportedImageError as exc:
                self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)
            return

        # GET /api/outputs/<id>/preview
        m = re.fullmatch(rf"/api/outputs/({ID})/preview", path)
        if m:
            conv_id = m.group(1)
            rec = state.get_conversion(conv_id)
            if not rec:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Converted preview not found."})
                return
            if not self._check_ownership(rec["ownerSid"], caller_sid):
                return
            self._send_user_preview(rec["previewKey"], fallback_name=rec["outputName"])
            return

        # GET /api/outputs/<id>/download
        m = re.fullmatch(rf"/api/outputs/({ID})/download", path)
        if m:
            conv_id = m.group(1)
            rec = state.get_conversion(conv_id)
            if not rec:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Converted file not found."})
                return
            if not self._check_ownership(rec["ownerSid"], caller_sid):
                return
            rng = self.headers.get("Range", "")
            if not rng or rng.startswith("bytes=0-"):
                self._track(
                    "download_start",
                    section="portal",
                    operation=f"download:{rec['format']}",
                    target_format=rec["format"],
                    sid=caller_sid,
                )
            self._send_stored_object(
                rec["storageKey"],
                content_type=rec["mimeType"],
                download_name=rec["outputName"],
                cache_control="no-store",
            )
            return

        if path == "/analytics":
            self._send_static_file(PUBLIC_DIR / "analytics.html", content_type="text/html; charset=utf-8")
            return

        if path == "/ads.txt":
            if ADSENSE_CLIENT_ID:
                pub_id = ADSENSE_CLIENT_ID.removeprefix("ca-")
                body = f"google.com, {pub_id}, DIRECT, f08c47fec0942fa0\n".encode("utf-8")
                self._send_bytes(
                    HTTPStatus.OK,
                    body,
                    content_type="text/plain; charset=utf-8",
                    cache_control="public, max-age=3600",
                )
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "ADSENSE_CLIENT_ID not configured."})
            return

        if path in ("/privacy", "/terms"):
            html_file = PUBLIC_DIR / f"{path.lstrip('/')}.html"
            body = _render_seo_html(html_file, canonical_path=path)
            self._send_bytes(
                HTTPStatus.OK,
                body,
                content_type="text/html; charset=utf-8",
                cache_control="no-cache",
            )
            return

        # Serve static frontend files from public/ (issue signed session cookie on SPA/index load)
        app_mode_routes: Dict[str, Optional[str]] = {
            "/": None,
            "": None,
            "/passport": "passport",
            "/studio": "studio",
            "/converter": "converter",
            "/verify": "verify",
            **{slug: "passport" for slug in SEO_COUNTRY_ROUTES},
        }
        is_app_route = path in app_mode_routes
        rel = "index.html" if is_app_route else path.lstrip("/")
        target = (PUBLIC_DIR / rel).resolve()
        set_cookie = None
        issued_sid = caller_sid
        if is_app_route or rel == "index.html":
            if not issued_sid:
                issued_sid, _tok, set_cookie = self._issue_session()
            host_hdr = (self.headers.get("Host") or "").lower()
            default_sec = "passport" if "visapassportimage" in host_hdr else "converter"
            visit_sec = app_mode_routes.get(path) or default_sec
            self._track("portal_visit", section=visit_sec, operation="page_load", sid=issued_sid)
            canon = "/" if path in ("/", "") else path
            body = _render_seo_html(PUBLIC_DIR / "index.html", canonical_path=canon)
            self._send_bytes(
                HTTPStatus.OK,
                body,
                content_type="text/html; charset=utf-8",
                cache_control="no-cache",
                set_cookie=set_cookie,
            )
            return

        if not str(target).startswith(str(PUBLIC_DIR.resolve())) or not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
            return

        ctype = "application/xml; charset=utf-8" if target.suffix.lower() == ".xml" else None
        cc = "no-cache" if target.suffix.lower() == ".html" else "public, max-age=300"
        self._send_static_file(target, content_type=ctype, cache_control=cc, set_cookie=set_cookie)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        bucket = "process" if path in ("/api/convert", "/api/passport/process", "/api/studio/process", "/api/batch/compose") else "general"
        if not self._check_rate_limit(bucket):
            return

        try:
            self._read_json()  # read + validate the body once, up front (bounded, never truncated)
        except BodyError as exc:
            self._send_json(exc.status, {"error": exc.message})
            return

        caller_sid, _ = self._resolve_caller_session(issue_if_missing=False)

        # 0. Client UI telemetry event (non-PII: section views, pause/resume, compare, sample)
        if path == "/api/analytics/event":
            body = self._read_json()
            ev = str(body.get("eventType", ""))
            # Only UI-originated events are accepted from clients; processing events are tracked server-side
            client_allowed = {
                "portal_visit",
                "section_view",
                "upload_pause",
                "upload_resume",
                "download_pause",
                "download_resume",
                "download_complete",
                "compare_open",
                "sample_load",
            }
            if ev not in client_allowed:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Unsupported analytics event type."})
                return
            self._track(
                ev,
                section=str(body.get("section", "portal")),
                operation=str(body.get("operation", "")),
                target_format=str(body.get("format", "")),
                country_code=str(body.get("country", "")),
                meta=body.get("meta") if isinstance(body.get("meta"), dict) else None,
                sid=caller_sid,
            )
            self._send_json(HTTPStatus.OK, {"ok": True})
            return

        # 1. Initialize resumable upload
        if path == "/api/uploads/init":
            try:
                body = self._read_json()
                filename = str(body.get("filename", "")).strip()[:255]
                file_size = int(body.get("fileSize", 0))
                chunk_size = int(body.get("chunkSize", 131072))
                total_chunks = int(body.get("totalChunks", 0))
                mime_type = str(body.get("mimeType", "application/octet-stream"))[:127]

                if not filename or file_size <= 0 or total_chunks < 1:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid upload parameters."})
                    return

                if file_size > MAX_UPLOAD_BYTES:
                    self._send_json(
                        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                        {
                            "error": f"File exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB upload limit.",
                            "maxUploadBytes": MAX_UPLOAD_BYTES,
                        },
                    )
                    return

                # Chunk geometry must be self-consistent: every chunk except the last is exactly chunkSize bytes,
                # so the server can verify each chunk's length and the total can never exceed fileSize.
                expected_chunks = -(-file_size // chunk_size) if chunk_size > 0 else 0
                if (
                    chunk_size < 1
                    or chunk_size > MAX_CHUNK_BYTES
                    or total_chunks != expected_chunks
                    or total_chunks > MAX_TOTAL_CHUNKS
                ):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {
                            "error": (
                                "Invalid chunk geometry: totalChunks must equal ceil(fileSize / chunkSize), "
                                f"chunkSize <= {MAX_CHUNK_BYTES:,} B and totalChunks <= {MAX_TOTAL_CHUNKS}."
                            ),
                        },
                    )
                    return

                # Cookieless API clients get their own signed session (cookie + token) instead of a shared
                # "anonymous" owner that anyone holding the upload id could use.
                session_token = set_cookie = None
                owner_sid = caller_sid
                if not owner_sid:
                    owner_sid, session_token, set_cookie = self._issue_session()

                upload_id = str(uuid.uuid4())
                state.create_upload(
                    upload_id=upload_id,
                    owner_sid=owner_sid,
                    original_name=filename,
                    mime_type=mime_type,
                    file_size=file_size,
                    chunk_size=chunk_size,
                    total_chunks=total_chunks,
                )
                self._track(
                    "upload_start",
                    section="portal",
                    operation="chunked_upload",
                    meta={"totalChunks": total_chunks},
                    sid=owner_sid,
                )

                payload: Dict[str, Any] = {
                    "uploadId": upload_id,
                    "uploadedChunks": [],
                    "totalChunks": total_chunks,
                    "expiresInSeconds": state.retention_seconds,
                }
                if session_token:
                    payload["sessionToken"] = session_token  # for clients that send X-ConvertOS-Session
                self._send_json(HTTPStatus.OK, payload, set_cookie=set_cookie)
            except (TypeError, ValueError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid upload parameters."})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            return

        # 2. Complete upload: assemble chunks -> magic-byte check -> inspect -> store object
        m = re.fullmatch(rf"/api/uploads/({ID})/complete", path)
        if m:
            upload_id = m.group(1)
            session = state.get_upload(upload_id)
            if not session:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Upload session not found."})
                return
            if not self._check_ownership(session["ownerSid"], caller_sid):
                return
            if session["status"] == "completed":
                self._send_json(HTTPStatus.CONFLICT, {"error": "Upload already completed."})
                return

            total_chunks = session["totalChunks"]
            received = session["receivedChunks"]
            if len(received) < total_chunks:
                missing = [i for i in range(total_chunks) if i not in received]
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": f"Missing {len(missing)} chunk(s).", "missingChunks": missing[:200]},
                )
                return

            work_dir = Path(tempfile.mkdtemp(prefix="assemble_", dir=WORK_TMP_DIR))
            try:
                staged = work_dir / f"{upload_id}.upload"
                storage.assemble_chunks(upload_id, total_chunks, staged)
                storage.delete_chunks(upload_id)

                actual_size = staged.stat().st_size
                if actual_size != session["fileSize"] or actual_size > MAX_UPLOAD_BYTES:
                    state.delete_upload(upload_id, storage)
                    self._send_json(
                        HTTPStatus.UNPROCESSABLE_ENTITY,
                        {"error": f"Assembled upload is {actual_size:,} B but {session['fileSize']:,} B were declared."},
                    )
                    return

                # Strict Magic-Byte validation (blocks spoofed HTML/JS/ZIP/EXE files!)
                is_valid_sig, sig_info = validate_image_magic_bytes(staged)
                if not is_valid_sig:
                    state.stats["magicByteRejections"] += 1
                    state.delete_upload(upload_id, storage)
                    self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": sig_info})
                    return

                # Extension comes from the verified signature, NOT the user-supplied filename
                ext = CANONICAL_EXT.get(sig_info, ".img")
                assembled_local = staged.with_name(f"{upload_id}{ext}")
                staged.rename(assembled_local)

                img, meta = open_any_image(assembled_local, work_dir, load_pixels=False)

                storage_key = f"uploads/{upload_id}{ext}"
                storage.put_object(
                    storage_key,
                    assembled_local,
                    content_type=INLINE_IMAGE_TYPES.get(ext, "application/octet-stream"),
                )

                web_friendly = {"jpeg", "jpg", "png", "webp", "gif", "avif"}
                if meta["format"] in web_friendly and ext in INLINE_IMAGE_TYPES:
                    preview_key = storage_key
                else:
                    preview_local = work_dir / f"{upload_id}.preview.png"
                    img.convert("RGBA").save(preview_local, format="PNG", compress_level=4)
                    preview_key = f"uploads/{upload_id}.preview.png"
                    storage.put_object(preview_key, preview_local, content_type="image/png")
                img.close()

                state.mark_upload_completed(
                    upload_id=upload_id,
                    storage_key=storage_key,
                    preview_key=preview_key,
                    width=meta["width"],
                    height=meta["height"],
                    fmt=meta["format"],
                    has_alpha=meta["hasAlpha"],
                    actual_size=actual_size,
                )
                self._track(
                    "upload_complete",
                    section="portal",
                    operation=f"input:{meta['format']}",
                    target_format=meta["format"],
                    sid=session["ownerSid"],
                )

                self._send_json(
                    HTTPStatus.OK,
                    {
                        "uploadId": upload_id,
                        "originalName": session["originalName"],
                        "size": actual_size,
                        "width": meta["width"],
                        "height": meta["height"],
                        "format": meta["format"],
                        "hasAlpha": meta["hasAlpha"],
                        "previewUrl": f"/api/uploads/{upload_id}/preview",
                    },
                )
            except ImageTooLargeError as exc:
                state.delete_upload(upload_id, storage)
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(exc)})
            except UnsupportedImageError as exc:  # verified format not enabled / no decoder on this host
                state.delete_upload(upload_id, storage)
                self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": str(exc)})
            except Exception as exc:
                state.delete_upload(upload_id, storage)  # chunks are already consumed; don't leave a dead session
                self._send_json(
                    HTTPStatus.UNPROCESSABLE_ENTITY,
                    {"error": f"Could not decode image: {exc}"},
                )
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)
            return

        # 3. Convert image
        if path == "/api/convert":
            work_dir = Path(tempfile.mkdtemp(prefix="conv_", dir=WORK_TMP_DIR))
            try:
                body = self._read_json()
                upload_id = str(body.get("uploadId", ""))
                options = body.get("options") or {}

                session = state.get_upload(upload_id)
                if not session or session.get("status") != "completed" or not session.get("storageKey"):
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Completed upload not found."})
                    return
                if not self._check_ownership(session["ownerSid"], caller_sid):
                    return

                local_src = storage.ensure_local(session["storageKey"], work_dir / Path(session["storageKey"]).name)
                result = convert_image(local_src, session["originalName"], options, work_dir / "out")
                _persist_output_record(result, upload_id=upload_id, owner_sid=session["ownerSid"])

                src_fmt = (session.get("format") or "img").lower()
                out_fmt = result["format"].lower()
                v_meta = result.get("verification") or {}
                self._track(
                    "convert",
                    section="converter",
                    operation=f"{src_fmt}->{out_fmt}",
                    target_format=out_fmt,
                    duration_ms=int(result.get("durationMs", 0)),
                    meta={
                        "targetSizeKb": int((options or {}).get("targetSizeKb") or 0),
                        "resizeMode": str((options or {}).get("resizeMode") or "original"),
                        "verifiedOk": bool(v_meta.get("allPassed", True)),
                        "advisoryCount": len(v_meta.get("advisories") or []),
                    },
                    sid=session["ownerSid"],
                )

                public_result = {k: v for k, v in result.items() if k not in ("outputPath", "previewPath")}
                public_result["uploadId"] = upload_id
                self._send_json(HTTPStatus.OK, public_result)
            except ImageTooLargeError as exc:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(exc)})
            except UnsupportedImageError as exc:
                self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)
            return

        # 3b. Process Passport / Visa compliant cropped photo
        if path == "/api/passport/process":
            work_dir = Path(tempfile.mkdtemp(prefix="pass_", dir=WORK_TMP_DIR))
            try:
                body = self._read_json()
                upload_id = str(body.get("uploadId", ""))
                spec_id = str(body.get("specId", ""))
                crop = body.get("crop") or {}
                options = body.get("options") or {}

                session = state.get_upload(upload_id)
                if not session or session.get("status") != "completed" or not session.get("storageKey"):
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Completed upload not found."})
                    return
                if not self._check_ownership(session["ownerSid"], caller_sid):
                    return

                local_src = storage.ensure_local(session["storageKey"], work_dir / Path(session["storageKey"]).name)
                result = process_passport_photo(
                    local_src, session["originalName"], spec_id, crop, options, work_dir / "out"
                )
                _persist_output_record(result, upload_id=upload_id, owner_sid=session["ownerSid"])
                sheet = result.get("printSheet")
                if sheet:
                    _persist_output_record(sheet, upload_id=upload_id, owner_sid=session["ownerSid"])

                country_code = str(result.get("spec", {}).get("countryName") or spec_id.split("-")[0]).upper()[:16]
                v_meta = result.get("verification") or {}
                self._track(
                    "passport_process",
                    section="passport",
                    operation=spec_id,
                    target_format="jpeg",
                    country_code=country_code,
                    duration_ms=int(result.get("durationMs", 0)),
                    meta={
                        "printSheet": bool(sheet),
                        "verifiedOk": bool(v_meta.get("allPassed", True)),
                        "advisoryCount": len(v_meta.get("advisories") or []),
                    },
                    sid=session["ownerSid"],
                )

                public_result = {
                    k: v for k, v in result.items() if k not in ("outputPath", "previewPath", "printSheet")
                }
                public_result["uploadId"] = upload_id
                if sheet:
                    public_result["printSheet"] = {
                        k: v for k, v in sheet.items() if k not in ("outputPath", "previewPath")
                    }
                self._send_json(HTTPStatus.OK, public_result)
            except ImageTooLargeError as exc:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(exc)})
            except UnsupportedImageError as exc:
                self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)
            return

        # 3c. Studio Editor
        if path == "/api/studio/process":
            work_dir = Path(tempfile.mkdtemp(prefix="studio_", dir=WORK_TMP_DIR))
            try:
                body = self._read_json()
                upload_id = str(body.get("uploadId", ""))
                edit = body.get("edit") or {}

                session = state.get_upload(upload_id)
                if not session or session.get("status") != "completed" or not session.get("storageKey"):
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Completed upload not found."})
                    return
                if not self._check_ownership(session["ownerSid"], caller_sid):
                    return

                local_src = storage.ensure_local(session["storageKey"], work_dir / Path(session["storageKey"]).name)
                result = process_studio_edit(local_src, session["originalName"], edit, work_dir / "out")
                _persist_output_record(result, upload_id=upload_id, owner_sid=session["ownerSid"])

                tools_used = []
                if edit.get("filter") and edit.get("filter") != "none":
                    tools_used.append(f"filter:{edit.get('filter')}")
                if edit.get("removeBg"):
                    tools_used.append("removeBg")
                if edit.get("blurRegions"):
                    tools_used.append("privacyBlur")
                if str(edit.get("watermarkText") or "").strip():
                    tools_used.append("watermark")
                if int(edit.get("cornerRadius") or 0) > 0:
                    tools_used.append("cutout")
                op_label = "+".join(tools_used) if tools_used else "crop/tone"
                v_meta = result.get("verification") or {}
                self._track(
                    "studio_process",
                    section="studio",
                    operation=op_label,
                    target_format=result["format"],
                    duration_ms=int(result.get("durationMs", 0)),
                    meta={
                        "verifiedOk": bool(v_meta.get("allPassed", True)),
                        "advisoryCount": len(v_meta.get("advisories") or []),
                    },
                    sid=session["ownerSid"],
                )

                public_result = {k: v for k, v in result.items() if k not in ("outputPath", "previewPath")}
                public_result["uploadId"] = upload_id
                self._send_json(HTTPStatus.OK, public_result)
            except ImageTooLargeError as exc:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(exc)})
            except UnsupportedImageError as exc:
                self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)
            return

        # 3d. Multi-Image Composer
        if path == "/api/batch/compose":
            work_dir = Path(tempfile.mkdtemp(prefix="compose_", dir=WORK_TMP_DIR))
            try:
                body = self._read_json()
                upload_ids = body.get("uploadIds") or []
                mode = str(body.get("mode", "merge-pdf"))
                options = body.get("options") or {}

                if not caller_sid:
                    self._check_ownership("", None)  # 403: composing requires the uploads' own session
                    return
                if not isinstance(upload_ids, list):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "uploadIds must be a list."})
                    return

                entries = []
                owner_sid = caller_sid
                for uid in upload_ids:
                    s = state.get_upload(str(uid))
                    if s and s.get("status") == "completed" and s.get("storageKey"):
                        if not self._check_ownership(s["ownerSid"], caller_sid):
                            return
                        loc = storage.ensure_local(s["storageKey"], work_dir / f"{uid}_{Path(s['storageKey']).name}")
                        entries.append((loc, s["originalName"]))

                if len(entries) < 2:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "Please upload at least 2 completed images to compose."},
                    )
                    return

                result = process_batch_compose(entries, mode, options, work_dir / "out")
                _persist_output_record(result, upload_id=str(upload_ids[0]), owner_sid=owner_sid)

                v_meta = result.get("verification") or {}
                self._track(
                    "batch_compose",
                    section="converter",
                    operation=mode,
                    target_format=result["format"],
                    duration_ms=int(result.get("durationMs", 0)),
                    meta={
                        "count": len(entries),
                        "verifiedOk": bool(v_meta.get("allPassed", True)),
                        "advisoryCount": len(v_meta.get("advisories") or []),
                    },
                    sid=owner_sid,
                )

                public_result = {k: v for k, v in result.items() if k not in ("outputPath", "previewPath")}
                self._send_json(HTTPStatus.OK, public_result)
            except ImageTooLargeError as exc:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(exc)})
            except UnsupportedImageError as exc:
                self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)
            return

        # 3e. Independent Re-Verify Any Photo Tool (/verify)
        if path == "/api/verify":
            work_dir = Path(tempfile.mkdtemp(prefix="verify_", dir=WORK_TMP_DIR))
            try:
                body = self._read_json()
                upload_id = str(body.get("uploadId", ""))
                spec_id = str(body.get("specId", "")).strip()
                custom = body.get("customRules") if isinstance(body.get("customRules"), dict) else {}

                session = state.get_upload(upload_id)
                if not session or session.get("status") != "completed" or not session.get("storageKey"):
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Completed upload not found."})
                    return
                if not self._check_ownership(session["ownerSid"], caller_sid):
                    return

                local_src = storage.ensure_local(session["storageKey"], work_dir / Path(session["storageKey"]).name)
                spec = PASSPORT_SPEC_MAP.get(spec_id) if spec_id else None

                if spec:
                    contract: Dict[str, Any] = {
                        "mode": "verify",
                        "expectedFormat": "jpeg",
                        "expectedWidth": int(spec["widthPx"]),
                        "expectedHeight": int(spec["heightPx"]),
                        "minKb": int(spec["minKb"]),
                        "maxKb": int(spec["maxKb"]),
                        "expectedDpi": int(spec["dpi"]),
                        "expectedColorMode": "RGB",
                        "stripMetadata": True,
                        "checkBackdrop": True,
                    }
                    op_name = spec["id"]
                    cc = str(spec.get("countryName") or spec["id"].split("-")[0]).upper()[:16]
                    target_fmt = "jpeg"
                else:
                    exp_fmt = str(custom.get("format") or "").strip().lower()
                    exp_w = int(custom.get("widthPx") or 0) or None
                    exp_h = int(custom.get("heightPx") or 0) or None
                    max_kb = int(custom.get("maxKb") or 0)
                    min_kb = int(custom.get("minKb") or 0)
                    contract = {
                        "mode": "verify",
                        "expectedFormat": exp_fmt or None,
                        "expectedWidth": exp_w,
                        "expectedHeight": exp_h,
                        "minKb": min_kb if (min_kb > 0 or max_kb > 0) and max_kb > 0 else None,
                        "maxKb": max_kb if max_kb > 0 and min_kb > 0 else None,
                        "targetSizeKb": max_kb if max_kb > 0 and min_kb == 0 else 0,
                        "expectedDpi": int(custom.get("dpi") or 0),
                        "stripMetadata": bool(custom.get("stripMetadata", True)),
                    }
                    op_name = "custom"
                    cc = ""
                    target_fmt = exp_fmt or str(session.get("format") or "")

                verification = verify_output_file(local_src, contract)
                self._track(
                    "verify_photo",
                    section="verify",
                    operation=op_name,
                    target_format=target_fmt,
                    country_code=cc,
                    meta={
                        "verifiedOk": bool(verification["allPassed"]),
                        "advisoryCount": len(verification.get("advisories") or []),
                    },
                    sid=session["ownerSid"],
                )

                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "uploadId": upload_id,
                        "spec": (
                            {
                                "id": spec["id"],
                                "title": spec["title"],
                                "countryName": spec["countryName"],
                                "countryFlag": spec["countryFlag"],
                                "physical": spec["physical"],
                                "portal": spec["portal"],
                                "minKb": int(spec["minKb"]),
                                "maxKb": int(spec["maxKb"]),
                            }
                            if spec
                            else None
                        ),
                        "verification": verification,
                        "canAutoFix": bool(spec),
                    },
                )
            except ImageTooLargeError as exc:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(exc)})
            except UnsupportedImageError as exc:
                self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)
            return

        # 4. Batch ZIP download
        if path == "/api/outputs/batch-zip":
            work_dir = Path(tempfile.mkdtemp(prefix="zip_", dir=WORK_TMP_DIR))
            try:
                body = self._read_json()
                ids = body.get("conversionIds") or []
                recs = []
                for cid in ids:
                    rec = state.get_conversion(cid)
                    if rec:
                        if not self._check_ownership(rec["ownerSid"], caller_sid):
                            return
                        recs.append(rec)

                if not recs:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "No matching converted files found."})
                    return

                buf = io.BytesIO()
                used_names: Dict[str, int] = {}
                with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for rec in recs:
                        name = rec["outputName"]
                        count = used_names.get(name, 0)
                        used_names[name] = count + 1
                        if count > 0:
                            p = Path(name)
                            name = f"{p.stem}-{count}{p.suffix}"
                        loc = storage.ensure_local(rec["storageKey"], work_dir / f"{rec['conversionId']}_{name}")
                        zf.write(loc, arcname=name)

                self._track(
                    "batch_zip",
                    section="converter",
                    operation=f"zip:{len(recs)}",
                    target_format="zip",
                    sid=caller_sid,
                )

                self._send_bytes(
                    HTTPStatus.OK,
                    buf.getvalue(),
                    content_type="application/zip",
                    download_name="VisaPassportImage-Batch.zip",
                )
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown endpoint."})

    def do_PUT(self) -> None:
        if not self._check_rate_limit("chunks"):
            return

        parsed = urllib.parse.urlparse(self.path)
        m = re.fullmatch(rf"/api/uploads/({ID})/chunks/(\d{{1,6}})", parsed.path)
        if not m:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown PUT endpoint."})
            return

        upload_id = m.group(1)
        chunk_idx = int(m.group(2))
        caller_sid, _ = self._resolve_caller_session(issue_if_missing=False)

        session = state.get_upload(upload_id)
        if not session:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Upload session not found."})
            return
        if not self._check_ownership(session["ownerSid"], caller_sid):
            return
        if session["status"] == "completed":
            self._send_json(HTTPStatus.CONFLICT, {"error": "Upload already completed."})
            return
        total_chunks = session["totalChunks"]
        if chunk_idx < 0 or chunk_idx >= total_chunks:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid chunk index."})
            return

        # Every chunk has an exact, server-known length (declared geometry validated at /init). Re-sending an
        # index therefore replaces it byte-for-byte and the stored total can never exceed fileSize.
        chunk_size = session["chunkSize"]
        expected_len = (
            chunk_size if chunk_idx < total_chunks - 1 else session["fileSize"] - chunk_size * (total_chunks - 1)
        )
        try:
            declared_len = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            declared_len = -1
        if expected_len <= 0 or expected_len > MAX_CHUNK_BYTES or declared_len != expected_len:
            too_big = declared_len > expected_len
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE if too_big else HTTPStatus.BAD_REQUEST,
                {"error": f"Chunk {chunk_idx} must be exactly {max(expected_len, 0):,} bytes (got {declared_len:,})."},
            )
            return

        try:
            data = self._read_body(max_bytes=expected_len)
        except BodyError as exc:
            self._send_json(exc.status, {"error": exc.message})
            return

        projected = session["bytesReceived"] + (0 if chunk_idx in session["receivedChunks"] else len(data))
        if projected > min(MAX_UPLOAD_BYTES, session["fileSize"]):
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"error": f"Upload exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit."},
            )
            return

        storage.save_chunk(upload_id, chunk_idx, data)
        counts = state.record_chunk(upload_id, chunk_idx, len(data))

        self._send_json(
            HTTPStatus.OK,
            {
                "uploadId": upload_id,
                "index": chunk_idx,
                "receivedCount": counts["receivedCount"],
                "totalChunks": total_chunks,
                "bytesReceived": counts["bytesReceived"],
            },
        )

    def do_DELETE(self) -> None:
        if not self._check_rate_limit("general"):
            return
        parsed = urllib.parse.urlparse(self.path)
        m = re.fullmatch(rf"/api/uploads/({ID})", parsed.path)
        if not m:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown DELETE endpoint."})
            return
        upload_id = m.group(1)
        caller_sid, _ = self._resolve_caller_session(issue_if_missing=False)
        session = state.get_upload(upload_id)
        if not session:
            # Never pass an id we know nothing about to the storage layer
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Upload session not found."})
            return
        if not self._check_ownership(session["ownerSid"], caller_sid):
            return
        state.delete_upload(upload_id, storage)
        self._send_json(HTTPStatus.OK, {"ok": True})


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    init_runtime()
    server = ReusableThreadingHTTPServer(("0.0.0.0", PORT), ConvertOSHandler)
    print(f"ConvertOS Portal running at http://localhost:{PORT}")
    print(
        f"Storage: {storage.name} | Persistence: SQLite WAL | Privacy TTL: {state.retention_seconds // 60} min"
    )
    print(f"Engine: Pillow + {'macOS sips (HEIC enabled)' if HAS_SIPS else 'Standard'}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down ConvertOS...")
        state.stop_sweeper()
        server.server_close()


if __name__ == "__main__":
    main()
