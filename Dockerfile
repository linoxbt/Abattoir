# One container, one URL: FastAPI serves /api, /mcp and the built React app (spec §0.1 rule 6).

# --- 1. frontend --------------------------------------------------------------------------------
FROM node:22-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070 AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# --- 2. app -------------------------------------------------------------------------------------
# Base images are pinned by digest so a rebuild gets the same OS layer (audit S-10). Refresh deliberately.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ABATTOIR_DATA_DIR=/data \
    PORT=8000
WORKDIR /app
# Every package pinned with hashes (scripts/lock.sh); pip refuses anything that does not match.
COPY requirements.lock ./
RUN pip install --require-hashes --no-deps -r requirements.lock
COPY abattoir/ abattoir/
COPY demo/ demo/
COPY scripts/ scripts/
COPY --from=web /web/dist web/dist
COPY deploy/entrypoint.sh /usr/local/bin/abattoir-entrypoint
COPY deploy/logging.json /app/deploy/logging.json
RUN useradd --create-home --uid 10001 abattoir \
    && mkdir -p /data /app/data \
    && chown -R abattoir:abattoir /data /app/data
# The entrypoint starts as root only to chown a mounted /data volume, then runs the server as `abattoir`.
ENTRYPOINT ["/usr/local/bin/abattoir-entrypoint"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/api/health', timeout=4)"
# One worker: audits, their event logs and the Gemini cache live in this process (D-032).
# Logs go to stdout (deploy/logging.json) so the platform does not tag every line as an error.
# Forwarded headers are trusted from any address because Railway's edge proxy has no fixed IP; nothing
# security-relevant depends on them: links use PUBLIC_BASE_URL and rate limits read the right-most
# X-Forwarded-For entry, which Railway's edge writes (D-049).
CMD ["sh", "-c", "exec uvicorn abattoir.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*' --log-config /app/deploy/logging.json --timeout-graceful-shutdown 5"]
