# Stage 1: Build Vue 3 + Vite frontend automatically (zero pre-build required)
FROM node:20-slim AS frontend-builder
WORKDIR /web
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Stage 2: Debian 12 runtime with Python 3.11 + Chromium + Xvfb + Openbox + x11vnc + noVNC
FROM debian:12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ENVIRONMENT=production \
    DEBIAN_FRONTEND=noninteractive \
    STATIC_DIR=/app/static \
    NOVNC_DIR=/usr/share/novnc \
    DB_PATH=/app/data/muse.db \
    HOME=/home/muse

RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-venv python3-pip ca-certificates git \
      chromium xvfb openbox xdotool x11vnc novnc fonts-wqy-microhei \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /tmp/.X11-unix && chmod 1777 /tmp/.X11-unix

WORKDIR /app
RUN addgroup --system muse && adduser --system --ingroup muse --home /home/muse muse \
    && mkdir -p /app/data /app/static /home/muse && chown -R muse:muse /app /home/muse

RUN python3 -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=muse:muse backend/app ./app
COPY --chown=muse:muse --from=frontend-builder /web/dist ./static

USER muse
EXPOSE 8910

HEALTHCHECK --interval=20s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8910/api/health', timeout=3)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8910"]
