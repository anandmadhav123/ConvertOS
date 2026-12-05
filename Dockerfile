# ConvertOS — Cloud Container (works on Hugging Face Spaces, Render, Koyeb, Fly.io, Railway)
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=7860 \
    STORAGE_BACKEND=local \
    RETENTION_SECONDS=3600 \
    TRUSTED_PROXIES="10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10,127.0.0.1"

WORKDIR /app

# TrueType fonts for crisp server-side watermarks on Linux
RUN apt-get update && \
    apt-get install -y --no-install-recommends fonts-dejavu-core && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY server ./server
COPY public ./public

# Run as non-root user with writable data directory (UID 1000 matches Hugging Face Spaces)
RUN useradd -m -u 1000 convertos && \
    mkdir -p /app/.convertos-data && \
    chown -R convertos:convertos /app

USER convertos

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"7860\")}/api/health', timeout=4)"

CMD ["python", "server/app.py"]
