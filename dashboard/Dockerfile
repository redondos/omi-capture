# omi-dashboard: Svelte app (web/) + Python API (api/) in one image.
# Source of truth: github.com/redondos/omi-capture, dashboard/. Copied into
# the deployment repo's docker/omi-dashboard/ by dashboard/dev/sync-to-deploy.sh and
# built in-cluster there. The build runs svelte-check, the web build and the
# API test suite; any failure fails the build.
FROM docker.io/oven/bun:1.3.14-slim AS web
WORKDIR /web
COPY web/package.json web/bun.lock ./
RUN bun install --frozen-lockfile
COPY web/ ./
RUN bun run check && bun run build

FROM docker.io/library/python:3.12.15-slim-trixie
RUN apt-get update \
 && apt-get install -y --no-install-recommends libopus0 \
 && rm -rf /var/lib/apt/lists/*
COPY api/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY api/auth.py api/loudness.py api/prom.py api/server.py api/store.py api/test_api.py /app/
COPY api/testdata /app/testdata
WORKDIR /app
RUN python -c "import zoneinfo; zoneinfo.ZoneInfo('America/New_York')" \
 && python -m unittest -v test_api \
 && rm -rf /app/__pycache__ /app/testdata /app/test_api.py
COPY --from=web /web/dist /app/static

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 OMI_DASH_STATIC=/app/static
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["python", "/app/server.py"]
