# SmartLab operations

[Application overview and local setup](../README.md) · [Release workflow](../.github/workflows/ci.yml)

Run commands from the repository root. Use a Python environment with the backend requirements installed. Keep credentials and evidence outside the working tree.

## Check history across a Web rollout

Use Python 3.11+ with the backend requirements installed. Run from the repository root on a machine with access to Web. The standalone check reads the latest 60 seconds ending at the last completed clip. Set WEB_URL to the actual URL and choose a new baseline path for each rollout.

```bash
python ops/check_continuity.py check http://localhost:8080 --seconds 60
python ops/check_continuity.py before "$WEB_URL" --ca ca.pem --namespace smartlab-prod --baseline before.json
# After the approved Web rollout has returned to Stable
python ops/check_continuity.py after "$WEB_URL" --ca ca.pem --namespace smartlab-prod --baseline before.json
```

Omit `--ca` when the host certificate is trusted by the OS. For a cluster, verify the current kubectl context first. With `--namespace` the tool reads Pod UIDs, container IDs, restart counts and image IDs for Core and Recorder. Omit it on both calls for a Web-only check without Kubernetes access. Keep evidence files outside source control.

The tool expects a healthy live feed and a running detector. It decodes a snapshot, compares live history rows with CSV and chart totals, checks clip coverage at one-second intervals and tests HTTP 206/416 for MP4 ranges. It reports missing seconds separately from recorded seconds without valid inference. A zero count is valid. The baseline contains operational metadata only. The after check waits for a completed clip covering its start, then rechecks the entire interval including the baseline (maximum two hours). Exit code 1 indicates a failed check. Review the JSON and stderr together. Range checks do not verify decoding of every video frame. Use the GitOps rollout observer for traffic weights, revisions and latency.

History sampling runs independently of SQLite commits. An in-memory queue holds up to 120 actual samples including the current transaction. A slow writer commits queued observations and their aggregates in batches. If full, new samples are dropped and counted. A process crash can lose uncommitted samples. Inspect `pending_samples` and `dropped_samples` in `/api/history/meta` or the internal metrics `smartlab_history_pending_samples` and `smartlab_history_dropped_samples_total`. The counters reset on restart. Missing observations are never backfilled with inferred values.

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
   `AWS_ACCOUNT_ID=<approved-account-id>` and `AWS_REGION=ap-southeast-2`. Use the account configured in the release validation script.
   CI rejects other destinations.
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

## YOLO latency and recovery

The live viewer accepts a result only while its source frame is younger than three seconds and belongs to the current camera session. Core caps the configured YOLO timeout at 2.4 seconds. On a direct HTTP(S) connection a watchdog limits the upload and response to the remaining time after connecting, even if the peer keeps sending partial data. An explicit system proxy uses the standard URL opener with a socket timeout. DNS resolution can take longer.

After a timeout, Core closes the connection and picks the newest frame at the next allowed FPS slot. Repeated failures and HTTP 429 responses retain exponential backoff. Missing counts stay null. No failed POST is replayed.

A timeout or a successful HTTP round trip of at least 1.25 seconds triggers more compact JPEG uploads on subsequent frames. Quality returns from 60 to the usual 85 after eight consecutive successful exchanges of at most one second each. Width, coordinate mapping, model settings and recorded video are unchanged. Compression can affect fine detail. Compare with labeled frames when measuring detection accuracy.

Use the internal Core metrics to distinguish these cases.

| Metric | Meaning |
| --- | --- |
| `smartlab_yolo_encode_ms`, `smartlab_yolo_request_bytes`, `smartlab_yolo_jpeg_quality` | Resize and encoding time, payload size and JPEG quality |
| `smartlab_yolo_http_ms`, `smartlab_inference_ms` | Last HTTP exchange and model time on the published frame. Scrapes can cross frame boundaries |
| `smartlab_yolo_timeouts_total`, `smartlab_yolo_compact_requests_total` | Cumulative timeouts and compact requests since Core started |

For an incident, check the CSV for consecutive missing samples and compare the timestamps to the Core logs. A 15-second monitoring scrape can miss a shorter interruption.
