FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# opencv-python-headless bundles FFmpeg; no system packages are needed.
RUN useradd --uid 10001 --create-home smartlab \
    && mkdir -p /data/history /data/recordings && chown -R smartlab /data

WORKDIR /srv
COPY backend/core-requirements.txt /srv/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app /srv/app

USER smartlab
EXPOSE 7474
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request as u; u.urlopen('http://127.0.0.1:' + os.getenv('PORT', '7474') + '/livez', timeout=3)"
CMD ["python", "-m", "app.server"]
