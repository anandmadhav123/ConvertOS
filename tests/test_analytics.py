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

            # Auth checks on analytics endpoints & HEAD /api/health monitor probe
            assert req(base, "HEAD", "/api/health")[0] == 200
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
            cr1_data = json.loads(cr1)
            cid1 = cr1_data["conversionId"]
            assert cr1_data["verification"]["allPassed"] is True
            assert cr1_data["sha256"] == cr1_data["verification"]["sha256"]

            _, pr1, _ = req(base, "POST", "/api/passport/process", {
                "uploadId": uid1, "specId": "us-passport-visa",
                "crop": {"x": 0.1, "y": 0.1, "width": 0.8, "height": 0.8}, "options": {}
            }, {"Cookie": cookie1})
            pr1_data = json.loads(pr1)
            assert pr1_data["verification"]["allPassed"] is True
            assert pr1_data["compliance"]["dimensionsOk"] is True
            assert pr1_data["compliance"]["dpiOk"] is True
            assert pr1_data["compliance"]["privacyOk"] is True
            # Verify WhatsApp-like smaller 320x320 crop produces soft advisory WITHOUT failing allPassed!
            _, pr_wa, _ = req(base, "POST", "/api/passport/process", {
                "uploadId": uid1, "specId": "us-passport-visa",
                "crop": {"x": 0.25, "y": 0.25, "width": 0.5, "height": 0.5}, "options": {}
            }, {"Cookie": cookie1})
            pr_wa_data = json.loads(pr_wa)
            assert pr_wa_data["verification"]["allPassed"] is True
            assert len(pr_wa_data["verification"]["advisories"]) >= 1

            # Verify 1-click Passport Background Color replacement (#DCEBFF Light Blue)
            _, pr_bg, _ = req(base, "POST", "/api/passport/process", {
                "uploadId": uid1, "specId": "us-passport-visa",
                "crop": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0},
                "options": {"replaceBg": True, "backgroundColor": "#DCEBFF", "bgTolerance": 35}
            }, {"Cookie": cookie1})
            pr_bg_data = json.loads(pr_bg)
            assert pr_bg_data["verification"]["allPassed"] is True
            assert pr_bg_data["verification"]["gateStatus"] == "CERTIFIED"
            assert pr_bg_data["verification"]["authenticated"] is True
            assert pr_bg_data["verification"]["qualityScore"] == 100
            assert len(pr_bg_data["verification"]["gateSignature"]) == 16
            bg_keys = {c["key"] for c in pr_bg_data["verification"]["checks"]}
            assert {"integrity", "dimensions", "aspectRatio", "format", "fileSize", "dpi", "colorMode", "backgroundColor", "privacy"} <= bg_keys
            st_bg_dl, bg_dl_bytes, _ = req(base, "GET", pr_bg_data["downloadUrl"], headers={"Cookie": cookie1})
            assert st_bg_dl == 200
            bg_out_img = Image.open(io.BytesIO(bg_dl_bytes))
            cr, cg, cb = bg_out_img.getpixel((2, 2))
            assert cr > 195 and cg > 210 and cb > 235, f"Expected #DCEBFF corner pixel, got {(cr, cg, cb)}"

            import hashlib
            st_dl, dl_bytes, _ = req(base, "GET", f"/api/outputs/{cid1}/download", headers={"Cookie": cookie1})
            assert st_dl == 200 and hashlib.sha256(dl_bytes).hexdigest() == cr1_data["sha256"]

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
            req(base, "POST", "/api/studio/process", {
                "uploadId": uid2, "edit": {"removeBg": True, "bgReplace": "#FFE4B5", "bgTolerance": 32, "outputFormat": "png"}
            }, {"Cookie": cookie2})

            # Batch Compose verification + SHA-256 integrity (collage + merge-pdf page count check)
            st_comp, raw_comp, _ = req(base, "POST", "/api/batch/compose", {
                "mode": "collage",
                "uploadIds": [uid2, uid2],
                "options": {"columns": 2, "paddingPx": 8, "bgColor": "#FFFFFF", "outputFormat": "png"}
            }, {"Cookie": cookie2})
            assert st_comp == 200, f"batch compose failed {st_comp}: {raw_comp}"
            comp_data = json.loads(raw_comp)
            assert comp_data["verification"]["allPassed"] is True
            assert comp_data["verification"]["gateStatus"] == "CERTIFIED"
            assert comp_data["sha256"] == comp_data["verification"]["sha256"]

            st_pdf, raw_pdf, _ = req(base, "POST", "/api/batch/compose", {
                "mode": "merge-pdf",
                "uploadIds": [uid2, uid2],
                "options": {"dpi": 150}
            }, {"Cookie": cookie2})
            assert st_pdf == 200
            pdf_data = json.loads(raw_pdf)
            assert pdf_data["verification"]["allPassed"] is True
            assert pdf_data["verification"]["measured"]["pages"] == 2

            # User visits /verify and runs standalone /api/verify checks (preset mismatch -> custom pass)
            req(base, "POST", "/api/analytics/event", {"eventType": "section_view", "section": "verify"}, {"Cookie": cookie2})
            st_vf1, raw_vf1, _ = req(base, "POST", "/api/verify", {
                "uploadId": uid2,
                "specId": "us-passport-visa",
            }, {"Cookie": cookie2})
            assert st_vf1 == 200
            vf1 = json.loads(raw_vf1)
            assert vf1["verification"]["allPassed"] is False
            assert vf1["canAutoFix"] is True

            st_vf2, raw_vf2, _ = req(base, "POST", "/api/verify", {
                "uploadId": uid2,
                "customRules": {"format": "png", "widthPx": 400, "heightPx": 400, "maxKb": 100}
            }, {"Cookie": cookie2})
            assert st_vf2 == 200
            vf2 = json.loads(raw_vf2)
            assert vf2["verification"]["allPassed"] is True, f"vf2={vf2}"

            # Reject bogus client event types
            st_bad, _, _ = req(base, "POST", "/api/analytics/event", {"eventType": "convert"}, {"Cookie": cookie2})
            assert st_bad == 400, "Client must not spoof server-only processing events"

            # Deep-link routes, SEO files & visapassportimage.com default section tracking
            st_pp, raw_pp, hdrs_pp = req(base, "GET", "/passport")
            assert st_pp == 200 and b"trust-bar" in raw_pp and "set-cookie" in hdrs_pp
            assert b'rel="canonical" href="https://visapassportimage.com/passport"' in raw_pp
            assert b"adsbygoogle.js" not in raw_pp
            assert req(base, "HEAD", "/passport")[0] == 200
            st_vf_pg, raw_vf_pg, _ = req(base, "GET", "/verify")
            assert st_vf_pg == 200 and b'rel="canonical" href="https://visapassportimage.com/verify"' in raw_vf_pg
            assert req(base, "HEAD", "/verify")[0] == 200
            robots_raw = req(base, "GET", "/robots.txt")[1]
            assert b"visapassportimage.com/sitemap.xml" in robots_raw
            assert b"OAI-SearchBot" in robots_raw and b"Claude-SearchBot" in robots_raw
            st_llms, raw_llms, _ = req(base, "GET", "/llms.txt")
            assert st_llms == 200 and b"VisaPassportImage" in raw_llms and b"/us-ds160-visa-photo" in raw_llms
            assert req(base, "HEAD", "/llms.txt")[0] == 200
            st_us, raw_us, _ = req(base, "GET", "/us-ds160-visa-photo")
            assert st_us == 200
            assert b'rel="canonical" href="https://visapassportimage.com/us-ds160-visa-photo"' in raw_us
            assert b'name="vpi-preset" content="US:us-passport-visa"' in raw_us
            assert b'"@type": "HowTo"' in raw_us
            assert req(base, "HEAD", "/pan-upsc-50kb-photo")[0] == 200
            sitemap_raw = req(base, "GET", "/sitemap.xml")[1]
            assert b"<loc>https://visapassportimage.com/passport</loc>" in sitemap_raw
            assert b"<loc>https://visapassportimage.com/verify</loc>" in sitemap_raw
            assert b"<loc>https://visapassportimage.com/us-ds160-visa-photo</loc>" in sitemap_raw
            assert b"<loc>https://visapassportimage.com/pan-upsc-50kb-photo</loc>" in sitemap_raw
            assert req(base, "GET", "/og-image.png")[0] == 200
            assert req(base, "GET", "/privacy")[0] == 200
            assert req(base, "GET", "/terms")[0] == 200
            assert req(base, "HEAD", "/google398a7b748b4093e2.html")[0] == 200
            assert req(base, "GET", "/google398a7b748b4093e2.html")[1] == b"google-site-verification: google398a7b748b4093e2.html"
            assert req(base, "GET", "/googleddeb94b5642c857a.html")[0] == 404
            assert req(base, "GET", "/ads.txt")[0] == 404
            assert b"noindex, nofollow" in req(base, "GET", "/analytics")[1]
            st_dom, _, hdrs_dom = req(base, "GET", "/", headers={"Host": "visapassportimage.com"})
            assert st_dom == 200 and "set-cookie" in hdrs_dom

            # Verify rich analytics summary!
            st_sum, raw_sum, _ = req(base, "GET", "/api/analytics/summary?days=30", headers={"Authorization": f"Bearer {token}"})
            assert st_sum == 200
            summary = json.loads(raw_sum)
            assert summary["users"]["uniqueWindow"] == 6, f"Expected 6 unique users, got {summary['users']}"
            assert summary["users"]["dauToday"] == 6
            assert summary["users"]["totalVisits"] == 6

            sec_map = {s["section"]: s for s in summary["sections"]}
            assert sec_map["converter"]["uniqueUsers"] == 1
            assert sec_map["passport"]["uniqueUsers"] == 1
            assert sec_map["studio"]["uniqueUsers"] == 1
            assert sec_map["verify"]["uniqueUsers"] == 1

            op_map = {o["eventType"]: o for o in summary["operations"]}
            assert op_map["convert"]["count"] == 1 and op_map["convert"]["uniqueUsers"] == 1
            assert op_map["passport_process"]["count"] == 3 and op_map["passport_process"]["uniqueUsers"] == 1
            assert op_map["studio_process"]["count"] == 2 and op_map["studio_process"]["uniqueUsers"] == 1
            assert op_map["batch_compose"]["count"] == 2 and op_map["batch_compose"]["uniqueUsers"] == 1
            assert op_map["verify_photo"]["count"] == 2 and op_map["verify_photo"]["uniqueUsers"] == 1
            assert op_map["upload_complete"]["count"] == 2 and op_map["upload_complete"]["uniqueUsers"] == 2
            assert op_map["download_start"]["count"] == 2

            q_stats = summary.get("quality", {})
            assert q_stats.get("totalVerifiedOutputs", 0) >= 4, f"Expected >=4 verified outputs, got {q_stats}"
            assert q_stats.get("passedOutputs", 0) >= 4
            assert q_stats.get("advisoryOutputs", 0) >= 1
            assert q_stats.get("verifyToolChecks", 0) == 2
            assert q_stats.get("verifyToolPassed", 0) == 1
            assert q_stats.get("passRatePct", 0) > 0

            assert summary["analyticsBackend"] == "sqlite"
            assert summary["analyticsPersistent"] is True

            # Verify CSV export
            st_csv, raw_csv, _ = req(base, "GET", "/api/analytics/export.csv?days=30", headers={"Authorization": f"Bearer {token}"})
            assert st_csv == 200
            rows = list(csv.reader(io.StringIO(raw_csv.decode("utf-8"))))
            assert rows[0][0] == "id" and len(rows) >= 10
            print(f"2. Analytics Summary & CSV Export OK -> {summary['users']['uniqueWindow']} users, {len(rows)-1} tracked events")
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    # 3. Verify PostgreSQL SQL adapter path (? -> %s, reconnect on OperationalError, Decimal avg_ms)
    import decimal, sqlite3, sys, threading
    sys.path.insert(0, str(root / "server"))
    import analytics as an_mod

    class FakeOpError(Exception):
        pass

    class FakePgCursor:
        def __init__(self, sq_conn, fail_once_state):
            self.sq_conn = sq_conn
            self.fail_once = fail_once_state
            self._rows = []

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params=()):
            assert "?" not in sql, f"Unconverted '?' placeholder in Postgres SQL: {sql}"
            if self.fail_once["drop_next"]:
                self.fail_once["drop_next"] = False
                raise FakeOpError("simulated idle disconnect")
            sq_sql = (
                sql.replace("%s", "?")
                .replace("BIGSERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
                .replace("DOUBLE PRECISION", "REAL")
            )
            cur = self.sq_conn.execute(sq_sql, params)
            self._rows = [dict(r) for r in cur.fetchall()] if cur.description else []
            for r in self._rows:
                if "avg_ms" in r and r["avg_ms"] is not None:
                    r["avg_ms"] = decimal.Decimal(str(r["avg_ms"]))

        def fetchone(self):
            return self._rows[0] if self._rows else None

        def fetchall(self):
            return self._rows

    class FakePgConn:
        def __init__(self, sq_conn, fail_once_state):
            self.sq_conn = sq_conn
            self.fail_once = fail_once_state
            self.closed = False

        def cursor(self):
            return FakePgCursor(self.sq_conn, self.fail_once)

        def close(self):
            self.closed = True

    sq = sqlite3.connect(":memory:", check_same_thread=False)
    sq.row_factory = sqlite3.Row
    fail_state = {"drop_next": False, "connects": 0}

    class FakePsycopg:
        OperationalError = FakeOpError
        InterfaceError = FakeOpError

        @staticmethod
        def connect(dsn, **kwargs):
            assert dsn.startswith("postgresql://")
            fail_state["connects"] += 1
            return FakePgConn(sq, fail_state)

    orig_pg, orig_row = an_mod.psycopg, an_mod.dict_row
    try:
        an_mod.psycopg = FakePsycopg
        an_mod.dict_row = object()
        pg_store = an_mod.AnalyticsStore(
            sqlite3.connect(":memory:"),
            threading.RLock(),
            b"test-secret",
            dsn="postgres://user:pass@ep-demo.neon.tech/neondb?sslmode=require",
        )
        assert pg_store.backend == "postgresql"
        assert pg_store.record_event("v1", "portal_visit", section="portal", operation="page_load")
        fail_state["drop_next"] = True  # force OperationalError + automatic reconnect!
        assert pg_store.record_event("v1", "convert", section="converter", operation="png->webp", target_format="webp", duration_ms=12)
        pg_sum = pg_store.get_summary(days=30)
        assert pg_sum["analyticsBackend"] == "postgresql"
        assert pg_sum["analyticsPersistent"] is True
        assert pg_sum["users"]["uniqueWindow"] == 1
        assert pg_sum["operations"][0]["avgMs"] == 12.0
        assert fail_state["connects"] >= 2
        pg_store.close()
        print("3. PostgreSQL Adapter & Reconnect Recovery OK")
    finally:
        an_mod.psycopg, an_mod.dict_row = orig_pg, orig_row

    # 4. Verify optional Google AdSense + Search Console injection & CSP update when configured
    ad_port = free_port()
    with tempfile.TemporaryDirectory() as ad_tmp:
        import shutil
        shutil.copytree(root / "server", Path(ad_tmp) / "server")
        shutil.copytree(root / "public", Path(ad_tmp) / "public")
        ad_env = {
            **os.environ,
            "PORT": str(ad_port),
            "ADSENSE_CLIENT_ID": "ca-pub-1234567890123456",
            "ADSENSE_SLOT_ID": "9876543210",
            "GOOGLE_SITE_VERIFICATION": "gsc-verify-xyz",
        }
        ad_proc = subprocess.Popen(
            [str(root / ".venv/bin/python"), str(Path(ad_tmp) / "server/app.py")],
            env=ad_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        ad_base = f"http://127.0.0.1:{ad_port}"
        try:
            for _ in range(40):
                try:
                    if req(ad_base, "GET", "/api/health")[0] == 200:
                        break
                except Exception:
                    time.sleep(0.15)
            else:
                raise RuntimeError("AdSense test server failed to boot")

            st_ads, raw_ads, _ = req(ad_base, "GET", "/ads.txt")
            assert st_ads == 200 and b"google.com, pub-1234567890123456, DIRECT, f08c47fec0942fa0" in raw_ads
            st_idx, raw_idx, hdr_idx = req(ad_base, "GET", "/")
            assert st_idx == 200
            assert b'name="google-adsense-account" content="ca-pub-1234567890123456"' in raw_idx
            assert b"pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=ca-pub-1234567890123456" in raw_idx
            assert b'data-ad-slot="9876543210"' in raw_idx
            assert b'data-ad-format="horizontal"' in raw_idx
            assert raw_idx.index(b"seo-faq-wrap") < raw_idx.index(b"ad-slot-shell") < raw_idx.index(b"site-footer")
            assert b'name="google-site-verification" content="gsc-verify-xyz"' in raw_idx
            assert "pagead2.googlesyndication.com" in hdr_idx.get("content-security-policy", "")
            assert "*.googlesyndication.com" in hdr_idx.get("content-security-policy", "")
            assert hdr_idx.get("referrer-policy") == "strict-origin-when-cross-origin"
            print("4. SEO, Sitemap, Policy Pages & AdSense Injection OK")
        finally:
            ad_proc.terminate()
            ad_proc.wait(timeout=5)

    # 5. Verify DOM IDs referenced in JS modules exist in corresponding HTML files
    idx_html = (root / "public/index.html").read_text(encoding="utf-8")
    an_html = (root / "public/analytics.html").read_text(encoding="utf-8")
    for js_name, html_text in [("verify_mode.js", idx_html), ("passport.js", idx_html), ("compare.js", idx_html), ("analytics_dashboard.js", an_html)]:
        js_text = (root / "public/js" / js_name).read_text(encoding="utf-8")
        missing = [
            el_id for el_id in re.findall(r"getElementById\(['\"]([A-Za-z0-9_-]+)['\"]\)", js_text)
            if f'id="{el_id}"' not in html_text
        ]
        assert not missing, f"{js_name} references missing HTML IDs: {missing}"
    print("5. Frontend DOM ID Binding Checks OK")


if __name__ == "__main__":
    main()