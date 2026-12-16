# =============================================================================
# RoleMule — self-hosted image
#
# Build: docker build -t rolemule .
# Run:   docker run -d -p 127.0.0.1:8000:8000 -v rolemule-data:/app/data rolemule
#
# Runtime image contains Python + the app only: no PostgreSQL client,
# no LibreOffice, no Node, no curl. ODT export uses the pure-Python odfpy path.
# =============================================================================

# -----------------------------------------------------------------------------
# STAGE 0: Frontend asset build (legacy esbuild + Vite/TS page entries)
# -----------------------------------------------------------------------------
FROM node:26-slim@sha256:d1bc497dd8ceb2b022365a924f667bca16d1cfe64079911ede70f426a8346818 AS frontend-builder

WORKDIR /app/ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --include=dev --no-audit --no-fund

COPY ui/static/css ./static/css
COPY ui/src ./src
COPY ui/build.mjs ./
COPY ui/scripts ./scripts
COPY ui/tsconfig.json ./
COPY ui/vite.config.ts ./
COPY ui/vite.entries.json ./
RUN npm run build && rm -f static/dist/js/*.map

# -----------------------------------------------------------------------------
# STAGE 1: Python dependency builder
# -----------------------------------------------------------------------------
FROM python:3.13-alpine@sha256:b47659d21a60135f52f162f9a9234784dcef99bdbaf6cd57c8486bfd0eddb29d AS builder

WORKDIR /app
RUN apk add --no-cache build-base linux-headers

COPY requirements.txt .
# langgraph-checkpoint-sqlite declares sqlite-vec, which ships no musllinux
# wheels and is unused by AsyncSqliteSaver at runtime (verified) — install
# the saver itself with --no-deps so Alpine builds don't need sqlite-vec.
RUN grep -v -e '^langgraph-checkpoint-sqlite==' -e '^sqlite-vec==' requirements.txt > /tmp/requirements-filtered.txt \
    && pip install --no-cache-dir --no-compile --user -r /tmp/requirements-filtered.txt \
    && pip install --no-cache-dir --no-compile --no-deps --user langgraph-checkpoint-sqlite==3.2.0

# -----------------------------------------------------------------------------
# STAGE 2: Runtime
# -----------------------------------------------------------------------------
FROM python:3.13-alpine@sha256:b47659d21a60135f52f162f9a9234784dcef99bdbaf6cd57c8486bfd0eddb29d AS runtime

WORKDIR /app

# Create the non-root user and the data directory *before* it becomes a volume,
# so a named volume inherits writable ownership.
RUN adduser -D -s /bin/sh appuser \
    && mkdir -p /app/data \
    && chown -R appuser:appuser /app

COPY --from=builder --chown=appuser:appuser /root/.local /home/appuser/.local
ENV PATH=/home/appuser/.local/bin:$PATH

COPY --chown=appuser:appuser . .
COPY --from=frontend-builder --chown=appuser:appuser /app/ui/static/dist ./ui/static/dist
# Strip CR too: a Windows checkout (or a zip download, which ignores
# .gitattributes) can ship CRLF, and `#!/bin/sh\r` fails to exec.
RUN tr -d '\r' < /app/docker-entrypoint.sh > /tmp/docker-entrypoint.sh \
    && mv /tmp/docker-entrypoint.sh /app/docker-entrypoint.sh \
    && chmod +x /app/docker-entrypoint.sh

USER appuser

ENV ROLEMULE_DATA_DIR=/app/data \
    ROLEMULE_MODE=local \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=45s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)" || exit 1

ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--timeout-keep-alive", "300"]
