#!/usr/bin/env python3
"""Regression tests for the CRITICAL findings of the ConvertOS security audit.

  C1  Unauthenticated DELETE path traversal (``DELETE /api/uploads/..`` wiped the whole data root)
  C2  Stored XSS: uploaded image polyglots served back as text/html / application/javascript
  C3  Cookieless ("anonymous") uploads readable / deletable by anyone holding the UUID
  C4  Upload integrity: 50 MiB cap bypass, unbounded totalChunks, truncated chunks silently stored
  C5  Decompression bombs / unbounded output canvases (Image.MAX_IMAGE_PIXELS = None)

Every group runs against a *disposable* server: ``server/`` and ``public/`` are copied into a temporary
directory and started on a free port with an isolated ``.convertos-data`` -- destructive probes can never
touch real user data. A memory watchdog SIGKILLs the disposable server if a probe makes it balloon.

    python3 tests/test_security_critical.py                 # test this checkout
    python3 tests/test_security_critical.py --src DIR       # test another checkout (e.g. a pre-fix snapshot)
    python3 tests/test_security_critical.py --only c1,c4    # run a subset

Exit status is non-zero if any check fails. Requires only the server's own dependencies (Pillow).
"""

import argparse
import hashlib
import http.cookiejar
import io
import json
import os
import random
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
RESULTS: List[Tuple[str, bool, str]] = []
SAFE_INLINE_TYPES = {
    "image/png", "image/jpeg", "image/gif", "image/webp", "image/avif",
    "image/bmp", "image/tiff", "image/x-icon", "image/vnd.microsoft.icon", "image/heic", "image/heif",
}


def check(name: str, ok: bool, evidence: str = "") -> None:
    RESULTS.append((name, bool(ok), evidence))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"\n         {evidence}" if evidence else ""))


# ----------------------------------------------------------------------------------------------------------
# Disposable server + HTTP helpers
# ----------------------------------------------------------------------------------------------------------
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Sandbox:
    """Copy of the app running on a free port with its own data root; removed on exit.

    ``env`` overrides server environment variables; ``pre_start(data_dir)`` can seed the data root before boot;
    ``restart(sig)`` stops the process (e.g. SIGKILL to simulate a crash) and boots again on the same data."""

    def __init__(self, src: Path, env: Optional[Dict[str, str]] = None, pre_start: Any = None) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="convertos-sectest-")).resolve()
        for sub in ("server", "public"):
            shutil.copytree(src / sub, self.dir / sub, ignore=shutil.ignore_patterns("__pycache__"))
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.data = self.dir / ".convertos-data"
        self.env = {k: v for k, v in os.environ.items() if k not in ("CONVERTOS_SECRET", "TRUSTED_PROXIES", "METRICS_TOKEN")}
        self.env.update(
            PORT=str(self.port),
            STORAGE_BACKEND="local",
            RATE_LIMIT_PROCESS="100000",
            RATE_LIMIT_GENERAL="100000",
            RATE_LIMIT_CHUNKS="100000",
            PYTHONUNBUFFERED="1",
        )
        self.env.update(env or {})
        if pre_start:
            self.data.mkdir(parents=True, exist_ok=True)
            pre_start(self.data)
        self._log = open(self.dir / "server.log", "ab")
        self.start()

    def start(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "server/app.py"], cwd=self.dir, env=self.env, stdout=self._log, stderr=subprocess.STDOUT
        )
        deadline = time.time() + 30
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"sandbox server exited early:\n{(self.dir / 'server.log').read_text()[-2000:]}")
            try:
                urllib.request.urlopen(self.base + "/api/health", timeout=1).read()
                return
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("sandbox server did not start within 30s")

    def restart(self, sig: int = signal.SIGTERM) -> None:
        if self.proc.poll() is None:
            self.proc.send_signal(sig)
            self.proc.wait(15)
        self.start()

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None

    def rss_mb(self) -> float:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(self.proc.pid)], capture_output=True, text=True).stdout
        return int(out.strip()) / 1024 if out.strip() else 0.0

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)
        self._log.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def __enter__(self) -> "Sandbox":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.stop()


class MemoryGuard:
    """Samples the sandbox RSS; SIGKILLs it if it exceeds ``limit_mb`` (protects the test machine)."""

    def __init__(self, sb: Sandbox, limit_mb: float = 1500) -> None:
        self.sb, self.limit, self.peak, self.killed = sb, limit_mb, 0.0, False
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set() and self.sb.alive:
            rss = self.sb.rss_mb()
            self.peak = max(self.peak, rss)
            if rss > self.limit:
                self.killed = True
                try:
                    os.kill(self.sb.proc.pid, signal.SIGKILL)
                except OSError:
                    pass
                return
            time.sleep(0.03)

    def __enter__(self) -> "MemoryGuard":
        self.peak = self.sb.rss_mb()
        self._t.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._stop.set()
        self._t.join(2)

    def note(self) -> str:
        return f"server RSS peak {self.peak:.0f} MiB" + (
            f" -- KILLED by test watchdog above {self.limit:.0f} MiB" if self.killed else ""
        )


class Client:
    """Browser-like client. ``browser=True`` loads /api/health first (as index.html does) to get a cookie."""

    def __init__(self, base: str, browser: bool = True, keep_cookies: bool = True) -> None:
        self.base = base
        self.jar = http.cookiejar.CookieJar()
        handlers = [urllib.request.HTTPCookieProcessor(self.jar)] if keep_cookies else []
        self.opener = urllib.request.build_opener(*handlers)
        if browser:
            self.request("GET", "/api/health")

    @property
    def cookie(self) -> Optional[str]:
        return next((c.value for c in self.jar if c.name == "convertos_sid"), None)

    def request(
        self, method: str, path: str, body: Any = None, headers: Optional[Dict[str, str]] = None, timeout: float = 300
    ) -> Tuple[int, bytes, Dict[str, str]]:
        hdrs = dict(headers or {})
        data = body
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(self.base + path, data=data, headers=hdrs, method=method)
        try:
            with self.opener.open(req, timeout=timeout) as r:
                return r.status, r.read(), {k.lower(): v for k, v in r.headers.items()}
        except urllib.error.HTTPError as e:
            return e.code, e.read(), {k.lower(): v for k, v in e.headers.items()}
        except (OSError, urllib.error.URLError) as e:  # server closed the socket (e.g. rejected an oversized body)
            return 0, repr(e).encode(), {}

    def json(self, method: str, path: str, body: Any = None, headers: Optional[Dict[str, str]] = None,
             timeout: float = 300) -> Tuple[int, Dict[str, Any]]:
        st, raw, _ = self.request(method, path, body, headers, timeout)
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            parsed = {"_raw": raw[:200].decode("latin-1")}
        return st, parsed if isinstance(parsed, dict) else {"_value": parsed}

    def upload(self, name: str, data: bytes, mime: str = "application/octet-stream",
               chunk_size: Optional[int] = None, headers: Optional[Dict[str, str]] = None
               ) -> Tuple[int, Dict[str, Any], Optional[str]]:
        cs = chunk_size or min(1024 * 1024, max(48 * 1024, -(-len(data) // 24)))  # mirrors uploader.js
        tc = max(1, -(-len(data) // cs))
        st, init = self.json("POST", "/api/uploads/init", {
            "filename": name, "fileSize": len(data), "mimeType": mime, "chunkSize": cs, "totalChunks": tc,
        }, headers)
        if st != 200:
            return st, init, None
        uid = init["uploadId"]
        for i in range(tc):
            cst, cres = self.json("PUT", f"/api/uploads/{uid}/chunks/{i}", data[i * cs:(i + 1) * cs],
                                  {**(headers or {}), "Content-Type": "application/octet-stream"})
            if cst != 200:
                return cst, cres, uid
        st, res = self.json("POST", f"/api/uploads/{uid}/complete", headers=headers)
        return st, res, uid


def raw_http(port: int, payload: bytes, shutdown_write: bool = False, timeout: float = 10.0) -> bytes:
    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    buf = b""
    try:
        s.sendall(payload)
        if shutdown_write:
            s.shutdown(socket.SHUT_WR)
        while True:
            d = s.recv(65536)
            if not d:
                break
            buf += d
    except (socket.timeout, OSError):
        pass
    finally:
        s.close()
    return buf


def status_of(resp: bytes) -> int:
    try:
        return int(resp.split(b"\r\n", 1)[0].split()[1])
    except (IndexError, ValueError):
        return 0


# ----------------------------------------------------------------------------------------------------------
# Fixtures
# ----------------------------------------------------------------------------------------------------------
def png_bytes(w: int = 64, h: int = 48) -> bytes:
    im = Image.new("RGB", (w, h), (10, 132, 255))
    ImageDraw.Draw(im).ellipse([w // 4, h // 4, 3 * w // 4, 3 * h // 4], fill=(255, 214, 10))
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def noisy_png(w: int, h: int) -> bytes:
    b = io.BytesIO()
    Image.frombytes("RGB", (w, h), random.Random(7).randbytes(w * h * 3)).save(b, "PNG")
    return b.getvalue()


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def blank_gray_png(w: int, h: int) -> bytes:
    """Valid all-black 8-bit grayscale PNG, streamed through zlib so huge canvases cost ~no RAM to build."""
    comp = zlib.compressobj(9)
    row = b"\x00" * (w + 1)
    idat = b"".join(comp.compress(row) for _ in range(h)) + comp.flush()
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def _gif_1x1() -> bytes:
    b = io.BytesIO()
    Image.new("P", (1, 1)).save(b, "GIF")
    return b.getvalue()


def gif_html_polyglot() -> bytes:
    return _gif_1x1() + b"<html><body><h1>stored-content probe</h1><script>document.title='XSS'</script></body></html>"


def gif_js_polyglot() -> bytes:
    """Valid GIF that is also valid JavaScript: GIF89a/*<binary>*/=1;<js>."""
    body = (b"GIF89a" + b"/*" + struct.pack("<H", 1) + b"\x80\x00\x00" + b"\x00\x00\x00\xff\xff\xff"
            + b"\x2c" + struct.pack("<HHHH", 0, 0, 1, 1) + b"\x00" + b"\x02\x02\x44\x01\x00" + b"\x3b")
    assert b"*/" not in body
    return body + b"*/=1;document.title='XSS-EXECUTED-'+document.domain;"


def _count_files(p: Path) -> int:
    return sum(1 for f in p.rglob("*") if f.is_file()) if p.exists() else 0


def _listing(p: Path) -> List[str]:
    return sorted(x.name for x in p.iterdir()) if p.exists() else ["<MISSING>"]


# ----------------------------------------------------------------------------------------------------------
# C1  Unauthenticated DELETE path traversal
# ----------------------------------------------------------------------------------------------------------
def group_c1(src: Path) -> None:
    print("\n=== C1  DELETE path traversal / cross-user deletion ===")
    with Sandbox(src) as sb:
        v = Client(sb.base)
        st, meta, uid = v.upload("victim.png", png_bytes(), "image/png")
        assert st == 200, f"setup upload failed: {st} {meta}"
        st, conv = v.json("POST", "/api/convert", {"uploadId": uid, "options": {"format": "webp"}})
        assert st == 200, f"setup convert failed: {st} {conv}"
        st, init = v.json("POST", "/api/uploads/init", {"filename": "inflight.png", "fileSize": 3 * 65536,
                                                         "mimeType": "image/png", "chunkSize": 65536, "totalChunks": 3})
        pend = init["uploadId"]
        v.request("PUT", f"/api/uploads/{pend}/chunks/0", b"\x89PNG" + os.urandom(65532),
                  {"Content-Type": "application/octet-stream"})

        secret = (sb.data / ".secret").read_bytes()
        before = {"root": _listing(sb.data), "objects": _count_files(sb.data / "objects"), "chunks": _listing(sb.data / "chunks")}
        codes: Dict[str, int] = {}
        for target in ("..", ".", "%2e%2e", "..%2f..", "%2E%2E%2F%2E%2E", str(uuid.uuid4())):
            req = f"DELETE /api/uploads/{target} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode()
            codes[target] = status_of(raw_http(sb.port, req))
            time.sleep(0.05)
        after = {"root": _listing(sb.data), "objects": _count_files(sb.data / "objects"), "chunks": _listing(sb.data / "chunks")}
        secret_ok = (sb.data / ".secret").is_file() and (sb.data / ".secret").read_bytes() == secret
        check("Cookieless DELETE of '..', '.', encoded and unknown ids deletes nothing",
              secret_ok and after == before and all(c in (400, 403, 404) for c in codes.values()),
              f"HTTP {codes}; data root {before['root']} -> {after['root']}; objects {before['objects']} -> "
              f"{after['objects']}; chunks {before['chunks']} -> {after['chunks']}; .secret intact={secret_ok}")

        dl = v.request("GET", conv.get("downloadUrl", "/x"))[0]
        sst, stat = v.json("GET", f"/api/uploads/{pend}/status")
        check("Victim's converted output and in-flight chunks survive the probes",
              dl == 200 and sst == 200 and stat.get("uploadedChunks") == [0],
              f"download HTTP {dl}; pending status HTTP {sst} uploadedChunks={stat.get('uploadedChunks')}")

        other = Client(sb.base)
        st_other = other.request("DELETE", f"/api/uploads/{uid}")[0]
        st_owner = v.request("DELETE", f"/api/uploads/{uid}")[0]
        st_after = v.request("GET", conv.get("downloadUrl", "/x"))[0]
        check("Only the owner can DELETE (other session 403; owner 200; output then 404)",
              st_other == 403 and st_owner == 200 and st_after == 404,
              f"other session -> {st_other}; owner -> {st_owner}; owner's download afterwards -> {st_after}")


# ----------------------------------------------------------------------------------------------------------
# C2  Stored XSS via Content-Type derived from the uploaded filename
# ----------------------------------------------------------------------------------------------------------
def group_c2(src: Path) -> None:
    print("\n=== C2  Uploaded polyglots must never be served as active content ===")
    with Sandbox(src) as sb:
        c = Client(sb.base)
        seen: Dict[str, str] = {}
        safe_all = True
        probes = (("landing.html", gif_html_polyglot()), ("payload.js", gif_js_polyglot()),
                  ("vector.svg", gif_html_polyglot()), ("page.xhtml", gif_html_polyglot()))
        for name, data in probes:
            st, meta, _ = c.upload(name, data, "image/gif")
            if st != 200:
                seen[name] = f"rejected at upload (HTTP {st})"
                continue
            pst, _, h = c.request("GET", meta["previewUrl"])
            ctype = h.get("content-type", "").split(";")[0].strip().lower()
            safe = pst == 200 and ctype in SAFE_INLINE_TYPES and h.get("x-content-type-options") == "nosniff"
            safe_all &= safe
            seen[name] = f"{ctype or '?'} (HTTP {pst})"
        check("Preview of a GIF named .html/.js/.svg/.xhtml is served as an image (nosniff)", safe_all,
              "; ".join(f"{k} -> {v}" for k, v in seen.items()))

        st, meta, uid = c.upload("real.png", png_bytes(), "image/png")
        pst, body, h = c.request("GET", meta.get("previewUrl", "/x"))
        check("Normal PNG preview still served inline as image/png",
              st == 200 and pst == 200 and h.get("content-type", "").startswith("image/png") and body.startswith(b"\x89PNG"),
              f"upload {st}; preview {pst} {h.get('content-type')}")


# ----------------------------------------------------------------------------------------------------------
# C3  Cookieless uploads world-accessible
# ----------------------------------------------------------------------------------------------------------
def group_c3(src: Path) -> None:
    print("\n=== C3  Uploads created without a cookie must stay private ===")
    with Sandbox(src) as sb:
        cli = Client(sb.base, browser=False)  # API client with a cookie jar that never loaded the UI
        st, meta, uid = cli.upload("cli.png", png_bytes(), "image/png")
        check("Cookieless API client can still complete its own upload", st == 200, f"/complete HTTP {st}")
        if st != 200:
            return
        b = Client(sb.base)
        nobody = Client(sb.base, browser=False, keep_cookies=False)
        probes = {
            "other session GET preview": b.request("GET", f"/api/uploads/{uid}/preview")[0],
            "other session POST convert": b.json("POST", "/api/convert", {"uploadId": uid, "options": {"format": "png"}})[0],
            "no cookie GET preview": nobody.request("GET", f"/api/uploads/{uid}/preview")[0],
            "no cookie GET inspect": nobody.request("GET", f"/api/uploads/{uid}/inspect")[0],
            "no cookie POST compose": nobody.json("POST", "/api/batch/compose", {"uploadIds": [uid, uid], "mode": "merge-pdf"})[0],
            "other session DELETE": b.request("DELETE", f"/api/uploads/{uid}")[0],
            "no cookie DELETE": nobody.request("DELETE", f"/api/uploads/{uid}")[0],
        }
        owner = cli.request("GET", f"/api/uploads/{uid}/preview")[0]
        check("Strangers get 403 on every endpoint; the uploader keeps access",
              all(v == 403 for v in probes.values()) and owner == 200 and cli.cookie is not None,
              f"{probes}; uploader preview -> {owner}; uploader was issued a session cookie={cli.cookie is not None}")

        hc = Client(sb.base, browser=False, keep_cookies=False)  # header-token client (no cookie support)
        data = png_bytes()
        st, init = hc.json("POST", "/api/uploads/init", {"filename": "h.png", "fileSize": len(data), "mimeType": "image/png",
                                                          "chunkSize": 65536, "totalChunks": 1})
        token = init.get("sessionToken")
        hdr = {"X-ConvertOS-Session": token} if token else {}
        pst = hc.json("PUT", f"/api/uploads/{init.get('uploadId')}/chunks/0", data,
                      {**hdr, "Content-Type": "application/octet-stream"})[0]
        cst = hc.json("POST", f"/api/uploads/{init.get('uploadId')}/complete", headers=hdr)[0]
        check("Header-only clients receive a sessionToken at /init and finish the upload with it",
              bool(token) and pst == 200 and cst == 200,
              f"init {st} sessionToken={'yes' if token else 'NO'}; chunk {pst}; complete {cst}")


# ----------------------------------------------------------------------------------------------------------
# C4  Upload integrity
# ----------------------------------------------------------------------------------------------------------
def group_c4(src: Path) -> None:
    print("\n=== C4  Upload size cap, chunk geometry and truncated bodies ===")
    with Sandbox(src) as sb:
        c = Client(sb.base)

        def init(fs: int, cs: int, tc: int) -> Tuple[int, Dict[str, Any]]:
            return c.json("POST", "/api/uploads/init", {"filename": "x.png", "fileSize": fs, "mimeType": "image/png",
                                                        "chunkSize": cs, "totalChunks": tc})

        s1, _ = init(5_000_000, 1, 5_000_000)
        s2, _ = init(300_000, 100_000, 10)
        s3, ok_init = init(300_000, 100_000, 3)
        check("/init rejects unbounded or inconsistent chunk geometry", s1 == 400 and s2 == 400 and s3 == 200,
              f"totalChunks=5,000,000 -> {s1}; 300,000 B @100,000 declaring 10 chunks -> {s2}; consistent 3 chunks -> {s3}")

        uid = ok_init.get("uploadId", "missing")
        big = os.urandom(20 * 1024 * 1024)
        codes = [c.request("PUT", f"/api/uploads/{uid}/chunks/{i}", big, {"Content-Type": "application/octet-stream"})[0]
                 for i in range(3)]
        short = c.request("PUT", f"/api/uploads/{uid}/chunks/0", os.urandom(50_000), {"Content-Type": "application/octet-stream"})[0]
        _, stat = c.json("GET", f"/api/uploads/{uid}/status")
        check("Chunks whose length differs from the declared geometry are rejected; bytesReceived <= fileSize",
              all(x != 200 for x in codes) and short != 200 and stat.get("bytesReceived", 1 << 40) <= 300_000
              and stat.get("uploadedChunks") == [],
              f"3 x 20 MiB PUT -> {codes}; 50,000 B for a 100,000 B slot -> {short}; "
              f"server bytesReceived={stat.get('bytesReceived')} uploadedChunks={stat.get('uploadedChunks')}")

        s4, t_init = init(300_000, 100_000, 3)
        tuid = t_init.get("uploadId", "missing")
        head = (f"PUT /api/uploads/{tuid}/chunks/1 HTTP/1.1\r\nHost: x\r\nCookie: convertos_sid={c.cookie}\r\n"
                f"Content-Type: application/octet-stream\r\nContent-Length: 100000\r\n\r\n").encode()
        tst = status_of(raw_http(sb.port, head + os.urandom(30_000), shutdown_write=True))
        _, tstat = c.json("GET", f"/api/uploads/{tuid}/status")
        check("A chunk body shorter than its Content-Length is rejected and not stored",
              tst == 400 and 1 not in (tstat.get("uploadedChunks") or []),
              f"sent 30,000 of 100,000 B then half-closed -> HTTP {tst}; uploadedChunks={tstat.get('uploadedChunks')}")

        data = noisy_png(420, 300)
        cs = 64 * 1024
        tc = -(-len(data) // cs)
        s5, r_init = init(len(data), cs, tc)
        ruid = r_init.get("uploadId", "missing")
        order = list(range(tc))
        random.Random(3).shuffle(order)
        put = lambda i: c.request("PUT", f"/api/uploads/{ruid}/chunks/{i}", data[i * cs:(i + 1) * cs],
                                  {"Content-Type": "application/octet-stream"})[0]
        first = [put(i) for i in order[: tc // 2]]
        _, mid = c.json("GET", f"/api/uploads/{ruid}/status")
        rest = [put(i) for i in order[tc // 2:]] + [put(order[0])]  # resume + one idempotent re-send
        cst, cres = c.json("POST", f"/api/uploads/{ruid}/complete")
        pst, pbytes, _ = c.request("GET", cres.get("previewUrl", "/x"))
        same = hashlib.sha256(pbytes).hexdigest() == hashlib.sha256(data).hexdigest()
        check("Paused/resumed upload with out-of-order + repeated chunks is bit-exact",
              all(x == 200 for x in first + rest) and len(mid.get("uploadedChunks", [])) == tc // 2 and cst == 200 and same,
              f"{tc} chunks; status mid-way {len(mid.get('uploadedChunks', []))}/{tc}; complete {cst}; "
              f"stored {len(pbytes):,} B sha256 match={same}")


# ----------------------------------------------------------------------------------------------------------
# C5  Decompression bombs / unbounded canvases
# ----------------------------------------------------------------------------------------------------------
def group_c5(src: Path) -> None:
    print("\n=== C5  Pixel limits (decompression bombs, oversized outputs) ===")
    with Sandbox(src) as sb:
        c = Client(sb.base)
        bomb = blank_gray_png(20000, 20000)
        with MemoryGuard(sb) as g:
            st, res, _ = c.upload("bomb.png", bomb, "image/png")
        check("400 MP decompression bomb is refused at upload (413)", st == 413 and not g.killed,
              f"{len(bomb):,} B PNG declaring 20000x20000 -> /complete HTTP {st} {str(res)[:110]}; {g.note()}")

        st, res, _ = c.upload("legit_157mp.png", blank_gray_png(15360, 10240), "image/png")
        check("Legit 157 MP image (largest audit fixture size) is still accepted", st == 200,
              f"/complete HTTP {st} {res.get('width')}x{res.get('height')}")

        st, res, uid = c.upload("photo_24mp.png", blank_gray_png(6000, 4000), "image/png")
        cst, cres = c.json("POST", "/api/convert", {"uploadId": uid, "options": {"format": "jpeg", "quality": 80}})
        check("Normal 24 MP conversion still works", st == 200 and cst == 200,
              f"upload {st}; convert {cst} -> {cres.get('width')}x{cres.get('height')}")

    with Sandbox(src) as sb:
        c = Client(sb.base)
        st, res, uid = c.upload("big64mp.png", blank_gray_png(8000, 8000), "image/png")
        with MemoryGuard(sb) as g:
            cst, cres = c.json("POST", "/api/convert", {"uploadId": uid, "options": {
                "format": "png", "resizeMode": "scale", "scalePercent": 400}}, timeout=180)
        check("Scaling past the pixel limit is refused before allocating (413)", cst == 413 and not g.killed,
              f"64 MP x 400% = 1,024 MP -> HTTP {cst} {str(cres)[:110]}; {g.note()}")

    with Sandbox(src) as sb:
        c = Client(sb.base)
        st, res, uid = c.upload("small.png", png_bytes(), "image/png")
        with MemoryGuard(sb) as g:
            sst, sres = c.json("POST", "/api/studio/process", {"uploadId": uid, "edit": {
                "borderWidth": 30000, "outputFormat": "png"}}, timeout=180)
        bounded = sst == 413 or (sst == 200 and sres.get("width", 1 << 30) <= 64 + 2 * 1000)
        check("Studio borderWidth cannot create a giant canvas", bounded and not g.killed,
              f"borderWidth=30000 on 64x48 -> HTTP {sst} {sres.get('width')}x{sres.get('height')}; {g.note()}")


GROUPS = {"c1": group_c1, "c2": group_c2, "c3": group_c3, "c4": group_c4, "c5": group_c5}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", type=Path, default=ROOT, help="checkout to test (must contain server/ and public/)")
    ap.add_argument("--only", default="", help="comma-separated subset of groups, e.g. c1,c4")
    args = ap.parse_args()
    src = args.src.resolve()
    selected = [g.strip().lower() for g in args.only.split(",") if g.strip()] or list(GROUPS)
    print(f"ConvertOS critical security regression tests -- source: {src}")
    t0 = time.perf_counter()
    for name in selected:
        try:
            GROUPS[name](src)
        except Exception as exc:  # a crashed group is a failure, keep going with the others
            check(f"{name.upper()} group completed without harness errors", False, f"{type(exc).__name__}: {exc}")
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed in {time.perf_counter() - t0:.1f}s")
    for name, _, _ in failed:
        print(f"  FAILED: {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())


