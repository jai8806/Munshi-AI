# API + WhatsApp webhook. Build from the repo root: docker build .
ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}

# ffmpeg converts Bulbul's WAV to OGG/Opus for WhatsApp voice notes.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY fixtures ./fixtures
COPY lyzr ./lyzr

ENV PORT=8000
# One worker: the webhook's retry guard and the in-memory store live in-process.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
