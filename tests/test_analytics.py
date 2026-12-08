#!/usr/bin/env python3
"""Analytics & Operator Dashboard end-to-end regression tests for ConvertOS."""

import csv
import io
import json
import os
import re
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from PIL import Image


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def req(base: str, method: str, path: str, body=None, headers=None):
    hdrs = dict(headers or {})
    data = body
    if isinstance(body, dict):
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    r = urllib.request.Request(base + path, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            return resp.status, resp.read(), {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as e:
        return e.code, e.read(), {k.lower(): v for k, v in e.headers.items()}


def main() -> None:
    root = Path(__file__).resolve().parent.parent

    # 1. Verify strict ESM syntax for tracker.js & analytics_dashboard.js + DOM IDs in analytics.html
    for jf in sorted((root / "public/js").glob("*.js")):
        res = subprocess.run(["node", "--input-type=module", "--check"], input=jf.read_text(), capture_output=True, text=True)
        assert res.returncode == 0, f"ESM syntax error in {jf.name}: {res.stderr}"

    an_html = (root / "public/analytics.html").read_text()
    an_ids = set(re.findall(r'\bid="([^"]+)"', an_html))
    dash_js = (root / "public/js/analytics_dashboard.js").read_text()
    for gid in re.findall(r"getElementById\(['\"]([^'\"]+)['\"]\)", dash_js):
        assert gid in an_ids, f"Missing DOM id '{gid}' in analytics.html"
    print("1. ESM syntax & analytics.html DOM ID integrity OK")

    # 2. Boot disposable server with METRICS_TOKEN configured
    port = free_port()
    token = "test-analytics-token-999"
    with tempfile.TemporaryDirectory() as tmpdir:
        # Copy minimal tree or run with isolated cwd? server uses PROJECT_ROOT from __file__,
        # so let's verify against isolated copy or test directly if clean.
        # Even cleaner: copy server/ + public/ into tmpdir so .convertos-data is 100% isolated!
        import shutil
        shutil.copytree(root / "server", Path(tmpdir) / "server")
        shutil.copytree(root / "public", Path(tmpdir) / "public")

        env = {**os.environ, "PORT": str(port), "METRICS_TOKEN": token}
        proc = subprocess.Popen(
            [str(root / ".venv/bin/python"), str(Path(tmpdir) / "server/app.py")],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        base = f"http://127.0.0.1:{port}"
        try:
            for _ in range(40):
                try:
                    st, _, _ = req(base, "GET", "/api/health")
                    if st == 200:
                        break
                except Exception:
                    time.sleep(0.15)
            else:
                raise RuntimeError("Server failed to boot")

            # Auth checks on analytics endpoints
            assert req(base, "GET", "/api/analytics/summary")[0] == 401
            assert req(base, "GET", "/api/analytics/export.csv")[0] == 401
            assert req(base, "GET", "/api/analytics/summary", headers={"Authorization": "Bearer wrong"})[0] == 401
            assert req(base, "GET", "/analytics")[0] == 200

            # Simulate 2 distinct users performing different sections & operations!
            # User 1: Visits portal, views converter & passport, uploads PNG, converts to WebP, processes US Passport, downloads
            st, _, hdrs1 = req(base, "GET", "/")
            assert st == 200
            cookie1 = hdrs1["set-cookie"].split(";")[0]

            req(base, "POST", "/api/analytics/event", {"eventType": "section_view", "section": "converter"}, {"Cookie": cookie1})
            req(base, "POST", "/api/analytics/event", {"eventType": "section_view", "section": "passport"}, {"Cookie": cookie1})

            buf = io.BytesIO()
            Image.new("RGB", (400, 400), (10, 132, 255)).save(buf, format="PNG")
            png_bytes = buf.getvalue()

            _, ir1, _ = req(base, "POST", "/api/uploads/init", {
                "filename": "u1.png", "fileSize": len(png_bytes), "mimeType": "image/png",
                "chunkSize": len(png_bytes), "totalChunks": 1
            }, {"Cookie": cookie1})
            uid1 = json.loads(ir1)["uploadId"]
            req(base, "PUT", f"/api/uploads/{uid1}/chunks/0", png_bytes, {"Content-Type": "application/octet-stream", "Cookie": cookie1})
            req(base, "POST", f"/api/uploads/{uid1}/complete", {}, {"Cookie": cookie1})
            _, cr1, _ = req(base, "POST", "/api/convert", {"uploadId": uid1, "options": {"format": "webp"}}, {"Cookie": cookie1})
            cid1 = json.loads(cr1)["conversionId"]
            req(base, "POST", "/api/passport/process", {
                "uploadId": uid1, "specId": "us-passport-visa",
                "crop": {"x": 0.1, "y": 0.1, "width": 0.8, "height": 0.8}, "options": {}
            }, {"Cookie": cookie1})
            req(base, "GET", f"/api/outputs/{cid1}/download", headers={"Cookie": cookie1})

            # User 2: Visits portal, switches to Studio Editor, processes Vivid + Blur
            st, _, hdrs2 = req(base, "GET", "/")
            cookie2 = hdrs2["set-cookie"].split(";")[0]
            assert cookie1 != cookie2
            req(base, "POST", "/api/analytics/event", {"eventType": "section_view", "section": "studio"}, {"Cookie": cookie2})
            req(base, "POST", "/api/analytics/event", {"eventType": "section_view", "section": "studio:style"}, {"Cookie": cookie2})
            _, ir2, _ = req(base, "POST", "/api/uploads/init", {
                "filename": "u2.png", "fileSize": len(png_bytes), "mimeType": "image/png",
                "chunkSize": len(png_bytes), "totalChunks": 1
            }, {"Cookie": cookie2})
            uid2 = json.loads(ir2)["uploadId"]
            req(base, "PUT", f"/api/uploads/{uid2}/chunks/0", png_bytes, {"Content-Type": "application/octet-stream", "Cookie": cookie2})
            req(base, "POST", f"/api/uploads/{uid2}/complete", {}, {"Cookie": cookie2})
            req(base, "POST", "/api/studio/process", {
                "uploadId": uid2, "edit": {"filter": "vivid", "outputFormat": "png"}
            }, {"Cookie": cookie2})

            # Reject bogus client event types
            st_bad, _, _ = req(base, "POST", "/api/analytics/event", {"eventType": "convert"}, {"Cookie": cookie2})
            assert st_bad == 400, "Client must not spoof server-only processing events"

            # Verify rich analytics summary!
            st_sum, raw_sum, _ = req(base, "GET", "/api/analytics/summary?days=30", headers={"Authorization": f"Bearer {token}"})
            assert st_sum == 200
            summary = json.loads(raw_sum)
            assert summary["users"]["uniqueWindow"] == 2, f"Expected 2 unique users, got {summary['users']}"
            assert summary["users"]["dauToday"] == 2
            assert summary["users"]["totalVisits"] == 2

            sec_map = {s["section"]: s for s in summary["sections"]}
            assert sec_map["converter"]["uniqueUsers"] == 1
            assert sec_map["passport"]["uniqueUsers"] == 1
            assert sec_map["studio"]["uniqueUsers"] == 1

            op_map = {o["eventType"]: o for o in summary["operations"]}
            assert op_map["convert"]["count"] == 1 and op_map["convert"]["uniqueUsers"] == 1
            assert op_map["passport_process"]["count"] == 1 and op_map["passport_process"]["uniqueUsers"] == 1
            assert op_map["studio_process"]["count"] == 1 and op_map["studio_process"]["uniqueUsers"] == 1
            assert op_map["upload_complete"]["count"] == 2 and op_map["upload_complete"]["uniqueUsers"] == 2
            assert op_map["download_start"]["count"] == 1

            # Verify CSV export
            st_csv, raw_csv, _ = req(base, "GET", "/api/analytics/export.csv?days=30", headers={"Authorization": f"Bearer {token}"})
            assert st_csv == 200
            rows = list(csv.reader(io.StringIO(raw_csv.decode("utf-8"))))
            assert rows[0][0] == "id" and len(rows) >= 10
            print(f"2. Analytics Summary & CSV Export OK -> {summary['users']['uniqueWindow']} users, {len(rows)-1} tracked events")
        finally:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    main()