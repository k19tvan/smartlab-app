# smartlab-app

Camera RTSP monitoring for the SmartLab room: live view, YOLO people counting through an HTTP API, occupancy history and 72-hour video playback.

```
smartlab-app/
├── relay (compose) # MediaMTX: the only client of the camera; core and recorder read rtsp://relay:8554/cam
├── frontend/      # HTML/CSS/JS + Nginx (port 8080), proxies the API to core
├── backend/       # core: RTSP capture, YOLO API client, MJPEG/HTTP API, SQLite history (port 7474)
├── recorder/      # FFmpeg ~30 s MP4 clips, 72-hour retention (own RTSP connection)
├── ops/           # backup.sh, restore-check.sh, smoke.sh
├── tests/         # unit tests
├── .github/workflows/
├── .env.example
├── .dockerignore
└── docker-compose.yaml
```

## Run locally

```bash
cp .env.example .env      # fill in CAMERA_RTSP_URL, YOLO_API_URL, YOLO_API_KEY
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose logs --tail=60 core recorder
pip install -r backend/requirements.txt
ops/smoke.sh              # requires curl and Python with OpenCV
```

Open http://localhost:8080. A clip appears about 30 s after the recorder starts. Only the relay needs the camera credentials. The Recorder uses FFmpeg with ffconcat file options (the system FFmpeg 4.4 build failed this check, FFmpeg 9 worked). Both readers and cleanup use the clip end time with a 72-hour cutoff. At 1 Mbit/s, 72 hours of video require about 32.4 GB plus overhead and free space. SQLite history has separate, unlimited retention.

For monitoring, `smartlab_recording_clips` counts completed clips in the mounted archive and `smartlab_last_clip_age_seconds` measures time since the latest clip ended. It is NaN without a clip. Only enable recording alerts on deployments with a mounted archive.

The smoke check requires a fresh, advancing frame counter, a decodable JPEG, a valid YOLO count (including zero) and private probes. Run `ops/smoke.sh http://127.0.0.1:8080 --require-recordings` after the first clip when testing the recorder. Omit the flag for the Web/Core-only smoke cluster. The reported FPS is a short sample of published frames.

## Configuration (`.env`, never committed)

| Variable | Used by | Meaning |
|---|---|---|
| `CAMERA_RTSP_URL` | relay | RTSP URL, credentials included |
| `YOLO_API_URL` | core | e.g. `http://192.168.20.150:7474/v1/detect` |
| `YOLO_API_KEY` | core | Bearer key for the YOLO API |
| `YOLO_API_TIMEOUT` | core | Seconds to wait per call (default 2) |
| `INFERENCE_FPS` | core | Max frames/s sent to YOLO, `0 < n <= 10` (default 2) |
| `DATABASE_PATH` | core | Set in `docker-compose.yaml` to `/data/history/history.sqlite3` |
| `RECORDING_PATH` | core, recorder | Set in `docker-compose.yaml` to `/data/recordings` |

## Camera access

The camera accepts one RTSP client at a time (a second one gets `453 Not Enough Bandwidth`), so the `relay` service is the only one that connects to `CAMERA_RTSP_URL`; core and recorder read from the relay.

The Docker host must be able to reach the camera. If it can't (for example a VM outside the camera LAN), forward the port through a machine that can, then point `.env` at the host's Docker gateway:

```bash
ssh -N -L 0.0.0.0:8554:<camera-ip>:554 <user>@<lan-host> &
# .env
CAMERA_RTSP_URL=rtsp://<user>:<password>@172.17.0.1:8554/Streaming/Channels/1
```

Alternatively connect the host to OpenVPN with a route to the camera subnet; containers reach it through the host's NAT.

## YOLO API contract

`POST` the raw `image/jpeg` body with `Authorization: Bearer <key>`. The response contains `boxes[]` with `xyxy`, `confidence` and `class_id`, plus `count` and `inference_ms`. Core downsizes frames to 1280 px wide before sending and maps boxes back to the source resolution. If the API fails, video continues, the state becomes `degraded`, the count is `null` and calls are retried with back-off; the recorder is unaffected.

## HTTP routes

Served through Nginx on 8080: `/`, `/api/status`, `/api/history[/meta|/rows|/export.csv]`, `/api/recordings`, `/recordings/<start>-<end>.mp4` (Range supported), `/stream.mjpg`, `/snapshot.jpg`. `/livez`, `/readyz` and `/metrics` exist on core:7474 only and return 404 through Nginx.

## Tests

```bash
pip install -r backend/requirements.txt
PYTHONPATH=backend python -m unittest discover -s tests -v
```

## Staging releases

The publisher validates all image digests before pushing. Each changed service
gets its own GitOps branch named `release/staging-<commit>-<service>` from the
same main commit. The GitOps workflow opens a separate Staging PR for each one.
Review and roll back each service independently. A retry skips an existing
branch with the same image and stops on a conflicting digest.

## SQLite backup and verification

Run on a host with read access to the history volume. Keep the checksum with the backup in trusted storage. Verify the downloaded pair in isolation before any recovery. This command never overwrites the live database.

```bash
DATABASE_PATH=/data/history/history.sqlite3 ops/backup.sh /backup
ops/restore-check.sh /download/history-YYYYMMDDTHHMMSSZ.sqlite3
```

Record the row count and first and last timestamps. Compare them to the source snapshot and a known sample. A checksum checks file integrity only. Keep the checksum protected from modification.

## Camera monitoring

The YOLO response count, when present, must match the number of returned boxes before filtering for person class 0. A valid empty scene has count 0. Invalid output or a missing fresh result yields a null count. After three seconds without a usable inference result, the camera can still serve raw frames. A reconnect starts a new median and FPS window.

Scrape the internal Core service at `/metrics`. Check `smartlab_camera_online`, `smartlab_frame_online` and `smartlab_inference_up` independently. The last metric requires an accepted fresh count. Compare `smartlab_yolo_request_ms` (last client call including JPEG encoding and network time) with `smartlab_inference_ms` (provider timing when available). Use `smartlab_inference_fps` for accepted output, and rates of `smartlab_inference_errors_total` and `smartlab_inference_dropped_total` for failed calls and discarded responses.
