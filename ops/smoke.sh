#!/usr/bin/env bash
# Run against Web, including through an EKS port-forward.
set -euo pipefail
exec python3 - "$@" <<'PY'
import argparse
import json
import subprocess
import time

import cv2
import numpy as np

parser = argparse.ArgumentParser()
parser.add_argument("base", nargs="?", default="http://localhost:8080")
parser.add_argument("--require-recordings", action="store_true")
args = parser.parse_args()


def get(path, expected=200):
    response = subprocess.run(["curl", "-sS", "--max-time", "4", "-w", "%{http_code}",
                               args.base.rstrip("/") + path], stdout=subprocess.PIPE)
    body, code = response.stdout[:-3], response.stdout[-3:]
    if response.returncode or code != str(expected).encode():
        raise SystemExit(f"{path}: expected HTTP {expected}, got {code!r}")
    return body


def sample():
    status = json.loads(get("/api/status"))
    age, count, frames = (status.get(k) for k in ("frame_age_seconds", "raw_count", "frames_published"))
    if not (status.get("camera_online") is True and status.get("online") is True
            and status.get("inference_state") == "running"
            and type(age) in (int, float) and 0 <= age < 3
            and type(count) is int and count >= 0 and type(frames) is int and frames > 0):
        raise SystemExit("Missing fresh camera or YOLO output")
    print(f"frames={frames} age={age}s people={count}")
    return frames


get("/")
get("/healthz")
for path in ("/livez", "/readyz", "/metrics"):
    get(path, 404)
clips = json.loads(get("/api/recordings"))
if not isinstance(clips, list) or (args.require_recordings and not clips):
    raise SystemExit("Recording list missing or empty")
first = sample()
start = time.monotonic()
jpeg = get("/snapshot.jpg")
if not jpeg.startswith(b"\xff\xd8") or cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR) is None:
    raise SystemExit("Invalid JPEG snapshot")
for _ in range(4):
    time.sleep(0.75)
    current = sample()
    if current > first:
        print(f"smoke ok: clips={len(clips)} published_fps={(current-first)/(time.monotonic()-start):.2f}")
        break
    if current < first:
        raise SystemExit("Frame counter reset during check")
else:
    raise SystemExit("Frame counter did not advance")
PY
