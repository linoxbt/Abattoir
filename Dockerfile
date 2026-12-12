# One container, one URL: FastAPI serves /api, /mcp and the built React app (spec §0.1 rule 6).

# --- 1. frontend --------------------------------------------------------------------------------
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# --- 2. app -------------------------------------------------------------------------------------
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ABATTOIR_DATA_DIR=/data \
    PORT=8000
WORKDIR /app
COPY requirements.txt ./
RUN pip install -r requirements.txt
COPY abattoir/ abattoir/
COPY demo/ demo/
COPY scripts/ scripts/
COPY --from=web /web/dist web/dist
COPY deploy/entrypoint.sh /usr/local/bin/abattoir-entrypoint
RUN useradd --create-home --uid 10001 abattoir \
    && mkdir -p /data /app/data \
    && chown -R abattoir:abattoir /data /app/data
# The entrypoint starts as root only to chown a mounted /data volume, then runs the server as `abattoir`.
ENTRYPOINT ["/usr/local/bin/abattoir-entrypoint"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/api/health', timeout=4)"
# One worker: audits, their event logs and the Gemini cache live in this process (D-032).
CMD ["sh", "-c", "exec uvicorn abattoir.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*' --timeout-graceful-shutdown 5"]
