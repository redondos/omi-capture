# One image for every server process (server/README.md):
#   ingest     default ENTRYPOINT, ingest.py: upload endpoint for the phone
#   worker     command: python /app/worker.py: transcription and speaker names
#   canary     command: python /app/canary.py: end-to-end test upload
#   archiver   command: python /app/archiver.py archive|verify|delete: off-site copy
# Stdlib HTTP + pyhpke. The build runs every test suite and fails on any failure.
FROM docker.io/library/python:3.12.15-slim-trixie

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt \
 && python -c "import pyhpke, cryptography"

COPY oggopus.py wire.py ingest.py client.py worker.py canary.py canary.ogg archiver.py \
     test_oggopus.py test_ingest.py test_worker.py test_archiver.py /app/
WORKDIR /app
RUN python -c "import zoneinfo; zoneinfo.ZoneInfo('America/New_York')" \
 && python -m unittest -v test_oggopus test_ingest test_worker test_archiver \
 && rm -rf /app/__pycache__

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
EXPOSE 8080 9090
ENTRYPOINT ["python", "/app/ingest.py"]
