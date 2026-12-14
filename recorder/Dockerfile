FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --create-home smartlab \
    && mkdir -p /data/recordings && chown -R smartlab /data

WORKDIR /app
COPY recorder/recorder.py /app/recorder.py

USER smartlab
CMD ["python", "/app/recorder.py"]
