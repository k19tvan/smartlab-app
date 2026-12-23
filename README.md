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

## Check history across a Web rollout

Use Python 3.11+ with the backend requirements installed. Run from the repository root on a machine with access to Web. The standalone check reads the latest 60 seconds ending at the last completed clip. Use the actual URL and a new baseline path for each rollout.

```bash
python ops/check_continuity.py check http://localhost:8080 --seconds 60
python ops/check_continuity.py before https://smartlab.lab.test --ca ca.pem --namespace smartlab-prod --baseline before.json
# After the approved Web rollout has returned to Stable
python ops/check_continuity.py after https://smartlab.lab.test --ca ca.pem --namespace smartlab-prod --baseline before.json
```

Omit `--ca` when the host certificate is trusted by the OS. For a cluster, verify the current kubectl context first. With `--namespace` the tool reads Pod UIDs, container IDs, restart counts and image IDs for Core and Recorder. Omit it on both calls for a Web-only check without Kubernetes access. Keep evidence files outside source control.

The tool expects a healthy live feed and a running detector. It decodes a snapshot, compares live history rows with CSV and chart totals, checks clip coverage at one-second intervals and tests HTTP 206/416 for MP4 ranges. It reports missing seconds separately from recorded seconds without valid inference. A zero count is valid. The baseline contains operational metadata only. The after check waits for a completed clip covering its start, then rechecks the entire interval including the baseline (maximum two hours). Exit code 1 indicates a failed check. Review the JSON and stderr together. Range checks do not verify decoding of every video frame. Use the GitOps rollout observer for traffic weights, revisions and latency.

History sampling runs independently of SQLite commits. An in-memory queue holds up to 120 actual samples including the current transaction. A slow writer commits queued observations and their aggregates in batches. If full, new samples are dropped and counted. A process crash can lose uncommitted samples. Inspect `pending_samples` and `dropped_samples` in `/api/history/meta` or the internal metrics `smartlab_history_pending_samples` and `smartlab_history_dropped_samples_total`. The counters reset on restart. Missing observations are never backfilled with inferred values.

## Configuration (`.env`, never committed)

| Variable | Used by | Meaning |
|---|---|---|
| `CAMERA_RTSP_URL` | relay | RTSP URL, credentials included |
| `YOLO_API_URL` | core | e.g. `http://192.168.20.150:7474/v1/detect` |
| `YOLO_API_KEY` | core | Bearer key for the YOLO API |
| `YOLO_API_TIMEOUT` | core | Seconds to wait per call (default 2) |
| `INFERENCE_FPS` | core | Max frames/s sent to YOLO, `0 < n <= 10` (default 2) |
| `DATABASE_PATH` | core, backup | Absolute SQLite history path. Both default to `/data/history/history.sqlite3` |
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

The inference worker reuses a direct HTTP(S) connection when the server supports keep-alive. It opens a new connection after four idle seconds or a server close. Configured system proxies still use the standard URL opener. Failed POSTs are never replayed by the worker. Recovery uses a fresh camera frame. Optimized JPEG encoding retains the same resolution and quality setting. Compare `yolo_request_ms` with `inference_ms` in `/api/status` to distinguish total request time from reported model time. Unavailable counts remain null.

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
Review and roll back each service independently. A retry leaves an existing
branch untouched. It checks that only the expected service image changed
since the branch split from `main` and stops on unexpected changes.

### Recover a staging branch without a PR

In GitHub App mode the publisher verifies the remote commit and opens a PR
for the exact service branch. Retrying a verified branch with no PR repairs
an interrupted release. A closed PR or an unexpected commit stops the retry.
The legacy deploy key can only push branches. If it warns that a branch already
exists, inspect the open and closed PRs in `smartlab-gitops` before recovery.

1. Inspect the branch diff and confirm the expected single staging digest.
2. In GitOps Actions, find **Validate staging charts** for the branch push
   at its current commit. Fix any reported error and rerun the failed jobs.
   For deploy-key pushes the GitOps `propose` job runs only on push.
3. If no push run exists, open a PR from the verified branch into `main`
   and check the validation results before merging. Never force-push a retry.

### Migrate the publisher to a GitHub App

Merge the GitOps workflow that validates one service per branch first. In
`smartlab-app`, the publisher runs only on `main` after tests, builds and
Compose checks pass. The installation token pushes the branch and opens
the PR. The GitOps workflow independently validates the change.

1. Give a dedicated GitHub App **Contents** and **Pull requests** read and write
   access plus the required metadata access. Install it only on
   `k19tvan/smartlab-gitops`. Review and approve both permissions on existing
   installations before activating the new publisher.
2. In **smartlab-app → Settings → Secrets and variables → Actions**, set
   repository variables `GITOPS_REPOSITORY=k19tvan/smartlab-gitops`,
   `AWS_ACCOUNT_ID=735750518195` and `AWS_REGION=ap-southeast-2`. These are
   the defaults for existing installations. CI rejects other destinations.
   Keep the existing `AWS_RELEASE_ROLE_ARN` for AWS OIDC.
3. Store the App's PEM private key as the repository secret
   `GITOPS_APP_PRIVATE_KEY`. Set the repository variable
   `GITOPS_APP_CLIENT_ID` to its client ID **last** to enable the App.
   With no client ID, the workflow continues to use `GITOPS_DEPLOY_KEY`.
   With a client ID, missing credentials or an App failure stop the release.
4. Verify the next changed service creates one release branch, a passing
   GitOps validation run and a single-service PR. An unchanged digest is
   skipped. After verification remove the legacy deploy key from GitOps and
   its secret from App. To revert during migration while both keys are
   available, explicitly unset `GITOPS_APP_CLIENT_ID`.

The [installation token action](https://github.com/actions/create-github-app-token/tree/v3.5.0)
requests `contents: write` and `pull-requests: write` for the validated GitOps repository and revokes
the short-lived token at job cleanup. [Checkout](https://github.com/actions/checkout/tree/v7.0.1)
manages the Git credentials for the push. Never store an installation token
as a repository secret.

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
