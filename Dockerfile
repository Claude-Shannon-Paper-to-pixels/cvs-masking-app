# Masking Application — one container: FastAPI API + built React UI on :8100.
#
#   docker compose up -d --build
#
# Patient files + SQLite live in the /data volume, never in the image.

# ── 1. Build the web UI ───────────────────────────────────────────────────────
# (built on the build machine's own platform — the output is plain JS/CSS, same for every CPU)
FROM --platform=$BUILDPLATFORM node:22-slim AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --legacy-peer-deps
COPY frontend/ ./
RUN npm run build

# ── 2. Python runtime ─────────────────────────────────────────────────────────
FROM python:3.12-slim

# opencv (pulled in by rapidocr) needs these shared libraries
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MG_DATA_DIR=/data

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY masking_core/ masking_core/
COPY backend/ backend/
COPY --from=ui /ui/dist frontend/dist

# Download the OCR models NOW, so the hospital server needs no internet.
RUN python -c "from masking_core.ocr_engine import get_engine; get_engine()"

RUN useradd --system --uid 10001 masking \
 && mkdir -p /data && chown masking /data
USER masking
VOLUME ["/data"]

EXPOSE 8100
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8100/api/config', timeout=4)"

# ONE worker: masking runs one document at a time inside this process.
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8100", "--workers", "1", "--proxy-headers", "--forwarded-allow-ips", "*"]
