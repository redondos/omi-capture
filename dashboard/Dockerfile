# omi-dashboard: Svelte app (web/) + Python API (api/) in one image.
# Build from the repository root: docker build dashboard/. The build runs
# svelte-check, the web build and the API test suite; any failure fails the build.
FROM docker.io/oven/bun:1.3.14-slim AS web
WORKDIR /web
COPY web/package.json web/bun.lock ./
RUN bun install --frozen-lockfile
COPY web/ ./
RUN bun run check && bun run build

FROM docker.io/library/python:3.12.15-slim-trixie
# tzdata-legacy: browsers report ICU's zone names, which include links such as
# America/Mendoza or Asia/Calcutta that trixie moved out of tzdata. Without them
# the API cannot use the viewer's zone (X-Omi-TZ) and falls back to OMI_TZ.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libopus0 tzdata-legacy \
 && rm -rf /var/lib/apt/lists/*
COPY api/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY api/auth.py api/loudness.py api/prom.py api/server.py api/store.py api/test_api.py /app/
COPY api/testdata /app/testdata
WORKDIR /app
RUN python -c "import zoneinfo; zoneinfo.ZoneInfo('America/New_York'); zoneinfo.ZoneInfo('America/Mendoza')" \
 && python -m unittest -v test_api \
 && rm -rf /app/__pycache__ /app/testdata /app/test_api.py
COPY --from=web /web/dist /app/static

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 OMI_DASH_STATIC=/app/static
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["python", "/app/server.py"]
