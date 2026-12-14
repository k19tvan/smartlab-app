#!/usr/bin/env bash
# Integration smoke test against a running stack (default: docker compose on :8080).
# Usage: ops/smoke.sh [base-url]
set -euo pipefail

base="${1:-http://localhost:8080}"

curl -fsS "$base/healthz" >/dev/null && echo "web: ok"
curl -fsS "$base/api/status" | python3 -c '
import json, sys
s = json.load(sys.stdin)
print("camera_online=%s inference_state=%s raw_count=%s" % (s["camera_online"], s["inference_state"], s["raw_count"]))
assert s["camera_online"], "camera offline"
assert s["inference_state"] == "running", "YOLO API not running"
'
curl -fsS "$base/api/recordings" | python3 -c 'import json,sys; print("clips:", len(json.load(sys.stdin)))'
for probe in livez readyz metrics; do
  code="$(curl -s -o /dev/null -w '%{http_code}' "$base/$probe")"
  [ "$code" = "404" ] || { echo "/$probe must not be public (got $code)"; exit 1; }
done
echo "smoke ok"
