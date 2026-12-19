# App image: frontend build + application code on top of the base image
# (deploy/Dockerfile.base: OS, system packages, Python venv, pip deps).
# Code-only releases therefore add just two small layers over a stable base
# digest, so `docker pull` stays cheap.
#
# BASE_IMAGE defaults to the published amd64 base (`latest`); CI pins the
# content-hash tag matching this checkout's base inputs, and arm64 builds
# pass the `-arm64` variant. If you changed backend/requirements.txt or
# deploy/Dockerfile.base locally, rebuild the base first:
#   docker build -f deploy/Dockerfile.base -t ghcr.io/penginman/muse-hub-base:latest .
ARG BASE_IMAGE=ghcr.io/penginman/muse-hub-base:latest

# Stage 1: Build Vue 3 + Vite frontend automatically (zero pre-build required)
FROM node:20-slim AS frontend-builder
WORKDIR /web
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Stage 2: application code over the base runtime
# (WORKDIR /app, muse user, venv PATH and production env come from the base)
FROM ${BASE_IMAGE}

COPY --chown=muse:muse backend/app ./app
COPY --chown=muse:muse --from=frontend-builder /web/dist ./static

USER muse
EXPOSE 8910

HEALTHCHECK --interval=20s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8910/api/health', timeout=3)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8910"]
