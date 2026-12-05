---
title: ConvertOS
emoji: 🖼️
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
short_description: Zero-typing image converter, Studio editor & Passport/Visa photo studio
---

# ConvertOS — Effortless Image Studio

A minimalist, Apple-inspired image conversion web portal with **zero-typing controls**, **asynchronous chunked uploads with Pause & Resume**, and **complete format-specific parameters**.

## Quick Start

Requires **Python 3.12+** (developed on 3.13; pinned in `.python-version`) and **Pillow 13.0.0+**. The server refuses to start on older Pillow, so run it from the project virtualenv, not the system `python3`.

```bash
uv venv && uv pip install -r requirements.txt   # or: python3.13 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python server/app.py
```

Then open **http://localhost:8080** in your browser.

## Security-relevant configuration

| Variable | Default | Purpose |
|---|---|---|
| `TRUSTED_PROXIES` | *(empty)* | Comma-separated IPs/CIDRs of your reverse proxies (e.g. `127.0.0.1,10.0.0.0/8`). `X-Forwarded-For` is ignored unless the request comes from one of these. **Set this when running behind a proxy**, otherwise every user shares the proxy's rate-limit bucket. |
| `METRICS_TOKEN` | *(empty)* | Enables `GET /api/metrics` with `Authorization: Bearer <token>`. When unset, the endpoint returns 404. |
| `RETENTION_SECONDS` | `3600` | Privacy TTL for uploads and outputs. Files in the legacy `.convertos-data/uploads` and `outputs` dirs older than this are also removed. |
| `ORPHAN_GRACE_SECONDS` | `900` | Stored files or chunk sets that no database row references are deleted once older than this. |
| `SWEEP_INTERVAL_SECONDS` | `60` | How often the TTL and maintenance sweep runs. It also runs once at startup. |
| `MAX_IMAGE_PIXELS` | `200000000` | Pixel limit for decoded and produced images. Larger images get HTTP 413. |
| `SOCKET_TIMEOUT_SECONDS` | `120` | Idle or stalled connections are closed after this many seconds. |
| `ALLOWED_INPUT_FORMATS` | `png,jpeg,gif,webp,avif,bmp,tiff,ico,heic,psd` | Upload formats the server will decode. Opt-in extras: `jp2`, `qoi`, `ppm`. Unknown names stop the server at startup. Other formats get HTTP 415. |

**Decoder allowlist.** Each upload's format comes from its leading signature bytes, never the filename. The file is decoded only by that format's Pillow plugin. Every other Pillow opener (EPS, FPX, TGA, SPIDER, …) is unregistered at startup. macOS `sips` decodes HEIC only and is never a fallback for a file Pillow rejected. `olefile` is intentionally not installed.

Each server process keeps its temp files in its own locked `work/proc-*` directory. Directories left behind by a crashed process are reclaimed on the next startup or sweep.

## Tests

```bash
.venv/bin/python tests/test_decoder_allowlist.py    # runtime versions + decoder allowlist (in-process)
.venv/bin/python tests/test_security_critical.py    # critical security regressions (disposable servers)
.venv/bin/python tests/test_security_medium.py      # medium security regressions (disposable servers)
.venv/bin/python tests/verify_all.py                # end-to-end suite against a running server (CONVERTOS_URL)
```

## Highlights

- **Zero-Typing Controls**: Every format, quality stop, compression codec, resolution preset, rotation, and toggle is 100% click/drag driven.
- **10 Output Formats**: WebP, AVIF, HEIC (native macOS CoreGraphics via `sips`), JPEG, PNG (including 8-bit TinyPNG-style quantization), TIFF, GIF, BMP, ICO (single & multi-resolution), and PDF.
- **Asynchronous Resumable Uploads**: Files upload concurrently in binary chunks with real per-file and global **Pause / Resume** backed by server-side chunk reconciliation.
- **Before / After Visual Inspector**: Interactive split-slider preview modal with file-size savings and single or Batch ZIP download.
- **Apple-Inspired Minimalist UI**: Frosted glass surfaces, SF Pro typography, Light & Dark appearance toggle, drag-and-drop, clipboard paste (`⌘V`), and built-in studio sample images.

## Free Public Deployment (Docker)

ConvertOS includes a production `Dockerfile`, `.dockerignore`, and `render.yaml` ready for **$0 free cloud hosting**:

1. **Hugging Face Spaces (Recommended Free Tier — 2 vCPU / 16 GB RAM, No Credit Card)**:
   - Create a new **Space** → SDK: **Docker (Blank)** → push this repository (or upload files).
   - Set the Space `README.md` top header to `sdk: docker` and `app_port: 7860` to get an instant public `https://<user>-convertos.hf.space` URL.
2. **Render.com (1-Click Blueprint — 512 MB RAM Free Plan)**:
   - Push this repo to GitHub and create a **Blueprint** on Render (`render.yaml` is preconfigured with `/api/health`, `TRUSTED_PROXIES`, and `MAX_IMAGE_PIXELS=120000000`).
3. **Instant Public URL from Your Mac (Temporary)**:
   - `brew install cloudflared && cloudflared tunnel --url http://localhost:8080`

