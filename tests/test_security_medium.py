#!/usr/bin/env python3
"""Regression tests for the MEDIUM findings of the ConvertOS security audit.

  M1  Rate limiter keyed on a client-controlled X-Forwarded-For header (trivially bypassable) + unbounded state
  M2  /api/metrics exposed without authentication
  M3  Framework-generated errors (400/414/431/501/505) sent without the security headers
  M4  Files outliving the privacy TTL: legacy pre-migration dirs, storage objects / chunk sets no DB row points to
  M5  Temp files orphaned in work/ when the server crashes mid-request

Uses the same disposable-server harness as test_security_critical.py (isolated copy, free port, own data root).

    python3 tests/test_security_medium.py                 # test this checkout
    python3 tests/test_security_medium.py --src DIR       # test another checkout (e.g. a pre-fix snapshot)
    python3 tests/test_security_medium.py --only m1,m3
"""

import argparse
import importlib.util
import json
import os
import signal
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_security_critical import (  # noqa: E402  (shared harness)
    RESULTS, ROOT, Client, Sandbox, check, noisy_png, png_bytes, raw_http, status_of,
)

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None

TWO_DAYS_AGO = time.time() - 2 * 86400


def _age(path: Path, ts: float = TWO_DAYS_AGO) -> None:
    os.utime(path, (ts, ts))


def _write(path: Path, data: bytes = b"x" * 1024, old: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if old:
        _age(path)
    return path


def _headers(resp: bytes) -> Dict[str, str]:
    head = resp.split(b"\r\n\r\n", 1)[0].decode("latin-1").split("\r\n")[1:]
    return {k.strip().lower(): v.strip() for k, v in (h.split(":", 1) for h in head if ":" in h)}


# ----------------------------------------------------------------------------------------------------------
# M1  X-Forwarded-For trust + limiter memory
# ----------------------------------------------------------------------------------------------------------
def group_m1(src: Path) -> None:
    print("\n=== M1  Rate limiter must key on the real client, not a spoofable header ===")
    with Sandbox(src, env={"RATE_LIMIT_PROCESS": "20"}) as sb:
        c = Client(sb.base)
        codes = [c.json("POST", "/api/convert", {"uploadId": "x"}, {"X-Forwarded-For": f"10.0.{i // 256}.{i % 256}"})[0]
                 for i in range(40)]
        check("Default (no trusted proxy): rotating X-Forwarded-For cannot dodge the limit",
              codes[:20].count(429) == 0 and codes[20:].count(429) == 20,
              f"limit 20/min, 40 requests from one socket peer with 40 different XFF values -> 429 count {codes.count(429)} "
              f"(first 429 at #{codes.index(429) + 1 if 429 in codes else None})")

    with Sandbox(src, env={"RATE_LIMIT_PROCESS": "20", "TRUSTED_PROXIES": "127.0.0.1/32, ::1"}) as sb:
        c = Client(sb.base)
        spoofed = [c.json("POST", "/api/convert", {"uploadId": "x"},
                          {"X-Forwarded-For": f"6.6.{i // 256}.{i % 256}, 9.9.9.9"})[0] for i in range(30)]
        other = c.json("POST", "/api/convert", {"uploadId": "x"}, {"X-Forwarded-For": "9.9.9.10"})[0]
        check("Behind a trusted proxy: client = right-most untrusted hop; spoofed left hops ignored",
              spoofed.count(429) == 10 and other != 429,
              f"30 requests 'XFF: <rotating spoof>, 9.9.9.9' -> 429 count {spoofed.count(429)}; "
              f"different real client 9.9.9.10 -> {other}")

    spec = importlib.util.spec_from_file_location("security_under_test", src / "server" / "security.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    now = [1000.0]
    try:
        rl = mod.RateLimiter(clock=lambda: now[0])
        for i in range(20000):
            rl.check(f"203.0.{i // 256}.{i % 256}", bucket="general")
        peak = len(rl._buckets)
        now[0] += 3600
        rl.check("198.51.100.1", bucket="general")
        after = len(rl._buckets)
        check("Limiter state is pruned once client windows expire", peak >= 20000 and after <= 10,
              f"20,000 distinct clients -> {peak} buckets; 1 h later -> {after} buckets")
    except TypeError as exc:
        check("Limiter state is pruned once client windows expire", False, f"RateLimiter has no injectable clock/pruning: {exc}")


# ----------------------------------------------------------------------------------------------------------
# M2  /api/metrics authentication
# ----------------------------------------------------------------------------------------------------------
def group_m2(src: Path) -> None:
    print("\n=== M2  Operational metrics require a token ===")
    with Sandbox(src) as sb:
        st, raw, _ = Client(sb.base).request("GET", "/api/metrics")
        check("Without METRICS_TOKEN configured the endpoint is disabled (404)", st == 404,
              f"GET /api/metrics -> {st} {raw[:90]!r}")

    token = "m3trics-" + uuid.uuid4().hex
    with Sandbox(src, env={"METRICS_TOKEN": token}) as sb:
        c = Client(sb.base)
        none_st, _, none_h = c.request("GET", "/api/metrics")
        bad_st = c.request("GET", "/api/metrics", headers={"Authorization": "Bearer wrong-" + token})[0]
        ok_st, ok_raw, _ = c.request("GET", "/api/metrics", headers={"Authorization": f"Bearer {token}"})
        try:
            ok_body = json.loads(ok_raw)
        except ValueError:
            ok_body = {}
        check("With METRICS_TOKEN: no/wrong bearer -> 401, correct bearer -> 200 metrics",
              none_st == 401 and bad_st == 401 and ok_st == 200 and "activeUploads" in ok_body
              and "bearer" in none_h.get("www-authenticate", "").lower(),
              f"no auth {none_st} (WWW-Authenticate={none_h.get('www-authenticate')}); wrong token {bad_st}; "
              f"right token {ok_st} keys={sorted(ok_body)[:4]}...")


# ----------------------------------------------------------------------------------------------------------
# M3  Security headers on framework-generated errors
# ----------------------------------------------------------------------------------------------------------
def group_m3(src: Path) -> None:
    print("\n=== M3  Framework-generated error responses carry the security headers ===")
    with Sandbox(src) as sb:
        probes = {
            "unsupported method": b"GARBAGE / HTTP/1.1\r\nHost: x\r\n\r\n",
            "bad request syntax": b"GET / extra HTTP/1.1\r\nHost: x\r\n\r\n",
            "bad version": b"GET / FOO/1.1\r\nHost: x\r\n\r\n",
            "HTTP/9.9": b"GET / HTTP/9.9\r\nHost: x\r\n\r\n",
            "URI too long": b"GET /" + b"a" * 70000 + b" HTTP/1.1\r\nHost: x\r\n\r\n",
            "too many headers": b"GET / HTTP/1.1\r\n" + b"".join(b"X-H%d: v\r\n" % i for i in range(120)) + b"\r\n",
        }
        rows, ok_all = [], True
        for label, req in probes.items():
            resp = raw_http(sb.port, req)
            h = _headers(resp)
            ok = (status_of(resp) >= 400 and "content-security-policy" in h and h.get("x-content-type-options") == "nosniff"
                  and h.get("x-frame-options") == "DENY" and "html" not in h.get("content-type", ""))
            ok_all &= ok
            rows.append(f"{label}: {status_of(resp)} CSP={'content-security-policy' in h} "
                        f"nosniff={h.get('x-content-type-options') == 'nosniff'} type={h.get('content-type', '-')}")
        check("400/414/431/501/505 framework errors include CSP, nosniff, X-Frame-Options (no HTML body)", ok_all,
              "; ".join(rows))


# ----------------------------------------------------------------------------------------------------------
# M4  Privacy TTL backstop: legacy dirs + orphaned objects/chunks
# ----------------------------------------------------------------------------------------------------------
def group_m4(src: Path) -> None:
    print("\n=== M4  Nothing outlives the privacy TTL (legacy dirs, orphaned objects/chunks) ===")
    orphan_up, orphan_conv, orphan_chunk = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())

    def seed(data: Path) -> None:
        _write(data / "uploads" / "legacy_photo.jpg")
        _write(data / "outputs" / "abc123" / "legacy_out.webp")
        _write(data / "uploads" / "recent_legacy.jpg", old=False)  # younger than the TTL -> must be kept for now
        _write(data / "objects" / "uploads" / f"{orphan_up}.png")
        _write(data / "objects" / "outputs" / orphan_conv / "orphan.webp")
        _write(data / "chunks" / orphan_chunk / "000000.part")
        _age(data / "chunks" / orphan_chunk)

    with Sandbox(src, env={"SWEEP_INTERVAL_SECONDS": "5"}, pre_start=seed) as sb:
        d = sb.data
        gone = {
            "legacy uploads/legacy_photo.jpg": not (d / "uploads" / "legacy_photo.jpg").exists(),
            "legacy outputs/abc123/": not (d / "outputs" / "abc123").exists(),
            "orphan objects/uploads/<id>.png": not (d / "objects" / "uploads" / f"{orphan_up}.png").exists(),
            "orphan objects/outputs/<cid>/": not (d / "objects" / "outputs" / orphan_conv).exists(),
            "orphan chunks/<id>/": not (d / "chunks" / orphan_chunk).exists(),
        }
        kept = (d / "uploads" / "recent_legacy.jpg").exists()
        check("Startup sweep removes expired legacy files and orphaned objects/chunk sets",
              all(gone.values()) and kept,
              f"removed: {gone}; legacy file younger than TTL kept={kept}")

        c = Client(sb.base)
        st, meta, uid = c.upload("keep.png", png_bytes(), "image/png")
        cst, conv = c.json("POST", "/api/convert", {"uploadId": uid, "options": {"format": "webp"}})
        live_obj = d / "objects" / "uploads" / f"{uid}.png"
        out_dir = d / "objects" / "outputs" / conv.get("conversionId", "missing")
        for p in [live_obj, *out_dir.glob("*")]:
            if p.exists():
                _age(p)  # old mtime, but still referenced by a live DB row -> must survive
        late_orphan = _write(d / "objects" / "uploads" / f"{uuid.uuid4()}.png")
        time.sleep(7.5)  # > SWEEP_INTERVAL_SECONDS
        pv = c.request("GET", f"/api/uploads/{uid}/preview")[0]
        dl = c.request("GET", conv.get("downloadUrl", "/x"))[0]
        check("Periodic sweep removes new orphans but never DB-referenced objects",
              st == 200 and cst == 200 and not late_orphan.exists() and live_obj.exists() and pv == 200 and dl == 200,
              f"orphan planted after boot removed={not late_orphan.exists()}; referenced (aged) upload kept="
              f"{live_obj.exists()} preview {pv}; referenced output download {dl}")


# ----------------------------------------------------------------------------------------------------------
# M5  Crash-orphaned temp files
# ----------------------------------------------------------------------------------------------------------
def group_m5(src: Path) -> None:
    print("\n=== M5  Temp files from crashed processes are reclaimed ===")
    held: List[Any] = []

    def seed(data: Path) -> None:
        _write(data / "work" / "conv_legacy01" / "out.png")  # loose entry from the pre-fix layout
        _write(data / "work" / "proc-dead0001" / ".lock", b"")  # lock file nobody holds -> owner is dead
        _write(data / "work" / "proc-dead0001" / "conv_x" / "big.png")
        live = _write(data / "work" / "proc-alive001" / ".lock", b"", old=False)
        _write(data / "work" / "proc-alive001" / "conv_y" / "inflight.png", old=False)
        if fcntl:
            fh = open(live, "r+")
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)  # simulates another live server process
            held.append(fh)

    try:
        with Sandbox(src, pre_start=seed) as sb:
            w = sb.data / "work"
            listing = sorted(p.name for p in w.iterdir())
            own = [n for n in listing if n.startswith("proc-") and n not in ("proc-dead0001", "proc-alive001")]
            check("Startup reclaims dead-process and legacy work dirs, keeps a live process's dir",
                  "conv_legacy01" not in listing and "proc-dead0001" not in listing and "proc-alive001" in listing
                  and len(own) == 1,
                  f"work/ after boot: {listing}")

            c = Client(sb.base)
            st, meta, uid = c.upload("slow.png", noisy_png(3200, 2400), "image/png")
            box: Dict[str, Any] = {}
            t = threading.Thread(target=lambda: box.setdefault("r", c.json(
                "POST", "/api/convert", {"uploadId": uid, "options": {"format": "png", "compressionLevel": 9}}, timeout=120)))
            t.start()
            caught: List[str] = []
            deadline = time.time() + 20
            seeded = ("proc-alive001", "proc-dead0001", "conv_legacy01")
            while time.time() < deadline and not caught:
                caught = [str(p.relative_to(w)) for p in w.rglob("conv_*") if not any(s in str(p) for s in seeded)]
                time.sleep(0.02)
            sb.restart(signal.SIGKILL)  # crash mid-conversion, then boot on the same data root
            t.join(30)
            leftover = [x for x in caught if (w / x).exists()]
            check("SIGKILL mid-conversion: the orphaned temp dir is gone after restart",
                  st == 200 and bool(caught) and not leftover,
                  f"in-flight temp dirs at kill time: {caught or 'NONE CAUGHT'}; still present after restart: {leftover}")
    finally:
        for fh in held:
            fh.close()


GROUPS = {"m1": group_m1, "m2": group_m2, "m3": group_m3, "m4": group_m4, "m5": group_m5}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", type=Path, default=ROOT, help="checkout to test (must contain server/ and public/)")
    ap.add_argument("--only", default="", help="comma-separated subset of groups, e.g. m1,m4")
    args = ap.parse_args()
    src = args.src.resolve()
    selected = [g.strip().lower() for g in args.only.split(",") if g.strip()] or list(GROUPS)
    print(f"ConvertOS medium security regression tests -- source: {src}")
    t0 = time.perf_counter()
    for name in selected:
        try:
            GROUPS[name](src)
        except Exception as exc:
            check(f"{name.upper()} group completed without harness errors", False, f"{type(exc).__name__}: {exc}")
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed in {time.perf_counter() - t0:.1f}s")
    for name, _, _ in failed:
        print(f"  FAILED: {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())


