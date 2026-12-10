"""Production Security Layer for ConvertOS:
- HMAC-SHA256 Signed Session Cookies (per-browser ownership isolation)
- Strict Magic-Byte Image Signature Validation (blocks spoofed scripts/executables)
- Thread-Safe Per-IP Sliding-Window Rate Limiter
- Hardened HTTP Security Headers
"""

import hashlib
import hmac
import http.cookies
import ipaddress
import os
import re
import secrets
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple, Union

SESSION_COOKIE_NAME = "convertos_sid"
SESSION_HEADER_NAME = "X-ConvertOS-Session"


class SessionManager:
    """Issues and verifies HMAC-SHA256 signed session tokens for resource isolation."""

    def __init__(self, secret_file: Path) -> None:
        env_secret = os.environ.get("CONVERTOS_SECRET", "").strip()
        if env_secret:
            self._secret = env_secret.encode("utf-8")
        else:
            secret_file.parent.mkdir(parents=True, exist_ok=True)
            if secret_file.is_file():
                self._secret = secret_file.read_bytes().strip()
            else:
                raw = secrets.token_hex(32).encode("ascii")
                secret_file.write_bytes(raw)
                try:
                    os.chmod(secret_file, 0o600)
                except OSError:
                    pass
                self._secret = raw

    def _sign(self, sid: str) -> str:
        return hmac.new(self._secret, sid.encode("ascii"), hashlib.sha256).hexdigest()[:32]

    def create_token(self) -> Tuple[str, str]:
        sid = secrets.token_urlsafe(18)
        token = f"{sid}.{self._sign(sid)}"
        return sid, token

    def verify_token(self, token: Optional[str]) -> Optional[str]:
        if not token or "." not in token:
            return None
        sid, sig = token.rsplit(".", 1)
        if not sid or not sig:
            return None
        expected = self._sign(sid)
        if hmac.compare_digest(sig, expected):
            return sid
        return None

    def extract_session(self, headers: Any) -> Tuple[Optional[str], bool]:
        """Return (verified_sid, had_invalid_cookie). Checks X-ConvertOS-Session header then Cookie."""
        hdr_tok = headers.get(SESSION_HEADER_NAME)
        if hdr_tok:
            sid = self.verify_token(hdr_tok.strip())
            return sid, sid is None

        raw_cookie = headers.get("Cookie")
        if raw_cookie:
            jar = http.cookies.SimpleCookie()
            try:
                jar.load(raw_cookie)
            except Exception:
                return None, True
            if SESSION_COOKIE_NAME in jar:
                val = jar[SESSION_COOKIE_NAME].value
                sid = self.verify_token(val)
                return sid, sid is None

        return None, False

    def build_set_cookie_header(self, token: str, secure: bool = False, cross_site: bool = False) -> str:
        samesite = "SameSite=None" if (secure and cross_site) else "SameSite=Lax"
        parts = [
            f"{SESSION_COOKIE_NAME}={token}",
            "Path=/",
            "HttpOnly",
            samesite,
            "Max-Age=86400",
        ]
        if secure:
            parts.append("Secure")
        return "; ".join(parts)

    @staticmethod
    def can_access(owner_sid: str, caller_sid: Optional[str]) -> bool:
        """Enforce strict ownership isolation: a resource is accessible ONLY to the exact signed session
        that created it. There is deliberately no shared/"anonymous" owner -- cookieless API clients are
        issued their own signed session when they start an upload (see POST /api/uploads/init)."""
        if not owner_sid or not caller_sid or owner_sid == "anonymous":
            return False
        return hmac.compare_digest(owner_sid, caller_sid)


# ---------------------------------------------------------------------------
# Magic-Byte File Signature Validation
# ---------------------------------------------------------------------------
ISO_BMFF_IMAGE_BRANDS = {
    b"heic",
    b"heix",
    b"hevc",
    b"hevx",
    b"heim",
    b"heis",
    b"hevm",
    b"hevs",
    b"mif1",
    b"msf1",
    b"avif",
    b"avis",
    b"miaf",
}


def validate_image_magic_bytes(filepath: Path) -> Tuple[bool, str]:
    """Inspect real leading file signature bytes to block spoofed scripts/executables."""
    try:
        with open(filepath, "rb") as f:
            head = f.read(64)
    except OSError:
        return False, "Could not read uploaded file."

    if len(head) < 4:
        return False, "File is too small to be a valid image."

    # PNG
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return True, "png"
    # JPEG
    if head.startswith(b"\xff\xd8\xff"):
        return True, "jpeg"
    # GIF87a / GIF89a
    if head.startswith((b"GIF87a", b"GIF89a")):
        return True, "gif"
    # WebP (RIFF....WEBP)
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return True, "webp"
    # BMP
    if head.startswith(b"BM"):
        return True, "bmp"
    # TIFF (little / big endian, standard or BigTIFF)
    if head.startswith((b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")):
        return True, "tiff"
    # ICO / CUR
    if head.startswith((b"\x00\x00\x01\x00", b"\x00\x00\x02\x00")):
        return True, "ico"
    # HEIC / HEIF / AVIF (ISO Base Media File Format: ....ftyp<brand>)
    if len(head) >= 12 and head[4:8] == b"ftyp":
        major = head[8:12].lower()
        compat = head[12:48].lower()
        if major in ISO_BMFF_IMAGE_BRANDS or any(b in compat for b in ISO_BMFF_IMAGE_BRANDS):
            # 'mif1'/'miaf' are generic HEIF brands shared by AVIF and HEIC -- disambiguate via av1 brands
            if major in (b"avif", b"avis") or b"avif" in compat or b"avis" in compat:
                return True, "avif"
            return True, "heic"
    # PSD
    if head.startswith(b"8BPS"):
        return True, "psd"
    # JPEG 2000
    if head.startswith((b"\x00\x00\x00\x0cjP  ", b"\xff\x4f\xff\x51")):
        return True, "jp2"
    # QOI
    if head.startswith(b"qoif"):
        return True, "qoi"
    # PPM / PGM / PBM
    if head[:2] in (b"P1", b"P2", b"P3", b"P4", b"P5", b"P6"):
        return True, "ppm"

    return False, "Unsupported or spoofed file signature — only authentic image files are allowed."


# ---------------------------------------------------------------------------
# Client IP resolution (X-Forwarded-For is only honoured from trusted proxies)
# ---------------------------------------------------------------------------
IPNetwork = Union[ipaddress.IPv4Network, ipaddress.IPv6Network]


def parse_trusted_proxies(raw: str) -> List[IPNetwork]:
    """Parse TRUSTED_PROXIES, e.g. "127.0.0.1, 10.0.0.0/8, ::1". Empty -> trust no proxy (ignore XFF)."""
    nets: List[IPNetwork] = []
    for part in (raw or "").split(","):
        part = part.strip()
        if part:
            nets.append(ipaddress.ip_network(part, strict=False))
    return nets


def _ip_in(ip: str, nets: List[IPNetwork]) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return any(addr in n for n in nets)


def resolve_client_ip(peer_ip: str, forwarded_for: Optional[str], trusted: List[IPNetwork]) -> str:
    """Return the address rate limits should key on.

    X-Forwarded-For is client-controlled: it is ignored unless the TCP peer is a configured trusted proxy. Behind
    trusted proxies the chain is walked right-to-left (each proxy appends the address it saw) and the first hop
    that is not itself a trusted proxy is the client; anything to its left may be spoofed and is ignored."""
    if not trusted or not forwarded_for or not _ip_in(peer_ip, trusted):
        return peer_ip
    for hop in reversed([h.strip() for h in forwarded_for.split(",") if h.strip()]):
        try:
            addr = ipaddress.ip_address(hop)
        except ValueError:
            return peer_ip  # malformed hop where a proxy-written address must be: don't mint a fresh bucket
        if not _ip_in(str(addr), trusted):
            return str(addr)
    return peer_ip


# ---------------------------------------------------------------------------
# Per-IP Sliding-Window Rate Limiter
# ---------------------------------------------------------------------------
class RateLimiter:
    """Thread-safe per-IP sliding-window rate limiter with separate endpoint buckets.

    Idle client entries are pruned periodically, so memory stays proportional to clients active in the window."""

    PRUNE_INTERVAL_SECONDS = 60.0
    MAX_TRACKED_KEYS = 200_000  # hard ceiling: prune immediately when exceeded

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.limits: Dict[str, Tuple[int, int]] = {
            "chunks": (int(os.environ.get("RATE_LIMIT_CHUNKS", "2000")), 60),
            "process": (int(os.environ.get("RATE_LIMIT_PROCESS", "240")), 60),
            "general": (int(os.environ.get("RATE_LIMIT_GENERAL", "1200")), 60),
        }
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: Dict[Tuple[str, str], Deque[float]] = {}
        self._last_prune = clock()

    def _prune(self, now: float) -> None:
        max_window = max(w for _, w in self.limits.values())
        cutoff = now - max_window
        stale = [k for k, dq in self._buckets.items() if not dq or dq[-1] <= cutoff]
        for k in stale:
            del self._buckets[k]
        self._last_prune = now

    def check(self, client_ip: str, bucket: str = "general") -> Tuple[bool, int]:
        max_reqs, window_sec = self.limits.get(bucket, (600, 60))
        if max_reqs <= 0:
            return True, 0
        now = self._clock()
        cutoff = now - window_sec
        key = (client_ip or "unknown", bucket)

        with self._lock:
            if now - self._last_prune >= self.PRUNE_INTERVAL_SECONDS or len(self._buckets) > self.MAX_TRACKED_KEYS:
                self._prune(now)
            dq = self._buckets.get(key)
            if dq is None:
                dq = deque()
                self._buckets[key] = dq
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= max_reqs:
                retry_after = max(1, int(window_sec - (now - dq[0])) + 1)
                return False, retry_after
            dq.append(now)
            return True, 0


def resolve_adsense_client_id() -> str:
    """Return validated Google AdSense client ID (`ca-pub-...`) if configured, else empty string."""
    raw = os.environ.get("ADSENSE_CLIENT_ID", "").strip()
    return raw if re.fullmatch(r"ca-pub-\d{10,20}", raw) else ""


def build_security_headers() -> Tuple[Dict[str, str], bool]:
    """Build baseline security headers.

    When running inside Hugging Face Spaces (SPACE_ID env is auto-set by HF) or when FRAME_ANCESTORS
    is explicitly configured, allow framing from those origins and use SameSite=None; Secure cookies
    so the app works seamlessly inside the Space iframe as well as on its direct .hf.space URL.
    """
    ancestors_raw = os.environ.get("FRAME_ANCESTORS", "").strip()
    if not ancestors_raw and os.environ.get("SPACE_ID"):
        ancestors_raw = "https://huggingface.co"

    ancestors = " ".join(a for a in ancestors_raw.split() if a)
    frame_policy = f"'self' {ancestors}" if ancestors else "'none'"
    adsense_id = resolve_adsense_client_id()

    if adsense_id:
        img_src = (
            "'self' blob: data: https://pagead2.googlesyndication.com https://*.googlesyndication.com "
            "https://*.googleadservices.com https://*.doubleclick.net https://*.google.com "
            "https://*.gstatic.com https://*.adtrafficquality.google"
        )
        style_src = "'self' 'unsafe-inline' https://*.googlesyndication.com https://fonts.googleapis.com"
        font_src = "font-src 'self' data: https://fonts.gstatic.com https://*.gstatic.com; "
        script_src = (
            "'self' 'unsafe-inline' https://pagead2.googlesyndication.com https://*.googlesyndication.com "
            "https://partner.googleadservices.com https://*.googleadservices.com "
            "https://www.googletagservices.com https://*.doubleclick.net "
            "https://*.google.com https://*.gstatic.com https://*.adtrafficquality.google"
        )
        connect_src = (
            "'self' https://pagead2.googlesyndication.com https://*.googlesyndication.com "
            "https://*.googleadservices.com https://*.doubleclick.net https://*.google.com "
            "https://*.gstatic.com https://*.adtrafficquality.google"
        )
        frame_src = (
            "frame-src 'self' https://googleads.g.doubleclick.net https://*.doubleclick.net "
            "https://tpc.googlesyndication.com https://*.googlesyndication.com "
            "https://www.google.com https://*.google.com https://*.adtrafficquality.google; "
        )
        referrer_policy = "strict-origin-when-cross-origin"
    else:
        img_src = "'self' blob: data:"
        style_src = "'self' 'unsafe-inline'"
        font_src = ""
        script_src = "'self'"
        connect_src = "'self'"
        frame_src = ""
        referrer_policy = "no-referrer"

    headers: Dict[str, str] = {
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": referrer_policy,
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        "Content-Security-Policy": (
            "default-src 'self'; "
            f"img-src {img_src}; "
            f"style-src {style_src}; "
            f"{font_src}"
            f"script-src {script_src}; "
            f"connect-src {connect_src}; "
            f"{frame_src}"
            f"frame-ancestors {frame_policy}; "
            "base-uri 'self'"
        ),
    }
    if not ancestors:
        headers["X-Frame-Options"] = "DENY"
    return headers, bool(ancestors)


SECURITY_HEADERS, ALLOW_IFRAME_EMBED = build_security_headers()
