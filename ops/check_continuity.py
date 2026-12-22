"""Read-only Web acceptance and before/after checks. Never save images or counts."""
import argparse
import csv
import io
import json
import re
import ssl
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import cv2
import numpy as np


def require(condition, message):
    if not condition:
        raise ValueError(message)


class Web:
    def __init__(self, base, ca=None):
        url = urlsplit(base)
        require(url.scheme in ("http", "https") and url.hostname and url.username is None
                and not (url.query or url.fragment), "Expected Web URL without credentials or query")
        self.base = base.rstrip("/")
        self.context = ssl.create_default_context(cafile=ca)
        self.archive_seconds = 0.0

    def get(self, path, byte_range=None, expected=200):
        headers = {"Range": "bytes=" + byte_range} if byte_range else {}
        started = time.monotonic()
        try:
            response = urlopen(Request(self.base + path, headers=headers),
                               context=self.context, timeout=45 if path == "/api/recordings" else 20)
        except HTTPError as error:
            response = error
        except TimeoutError as error:
            raise TimeoutError(f"{path}: timed out") from error
        with response:
            require(response.status == expected, f"{path}: HTTP {response.status}, expected {expected}")
            data = response.read(8_000_001)
            require(len(data) <= 8_000_000, "Response exceeds 8 MB")
            if path == "/api/recordings":
                self.archive_seconds = max(self.archive_seconds, time.monotonic() - started)
            return data, response.headers

    def json(self, path):
        return json.loads(self.get(path)[0])

    def live(self):
        status = self.json("/api/status")
        count = status.get("raw_count")
        age = status.get("frame_age_seconds")
        require(status.get("camera_online") is True and status.get("online") is True
                and type(age) in (int, float) and 0 <= age < 3, "No fresh camera frame")
        require(status.get("inference_state") == "running" and type(count) is int and count >= 0,
                "Invalid inference output")
        require(not status.get("history", {}).get("write_error"), "History writer error")
        return status["frames_published"]

    def playback(self, clip):
        start, end = clip
        path = f"/recordings/{start}-{end}.mp4"
        data, headers = self.get(path, "0-63", 206)
        match = re.fullmatch(r"bytes 0-63/(\d+)", headers.get("Content-Range", ""))
        require(match and len(data) == 64 and data[4:8] == b"ftyp", "Bad MP4 header or Range")
        size = match[1]
        _, headers = self.get(path, size + "-", 416)
        require(headers.get("Content-Range") == "bytes */" + size, "Invalid 416 size")

    def history(self, start, end):
        # Rows are paged. Split by time so no query can exceed the API limit.
        rows = {}
        for left in range(start, end, 500):
            right = min(left + 500, end)
            page = self.json(f"/api/history/rows?start={left}&end={right}&limit=500")
            require(page["next_before"] is None, "Truncated history")
            for row in page["rows"]:
                ts, value = row["ts"], row["raw_count"]
                require(left <= ts < right and ts not in rows, "Duplicate or out-of-window sample")
                require(row["source"] == "live", "Unexpected imported sample")
                require(value is None or (type(value) is int and value >= 0), "Invalid count")
                rows[ts] = value
        query = f"?start={start}&end={end}"
        document = self.json("/api/history" + query)
        data, _ = self.get("/api/history/export.csv" + query)
        exported = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
        return compare(rows, exported, document, start, end)


def compare(rows, exported, document, start, end):
    pairs = []
    for item in exported:
        when = datetime.fromisoformat(item["sampled_at_utc"].replace("Z", "+00:00"))
        require(when.tzinfo is not None, "CSV timestamp without time zone")
        pairs.append((when.timestamp(), int(item["raw_count"]) if item["raw_count"] else None))
    require(pairs == sorted(rows.items()), "CSV and history rows disagree")
    valid = sum(v is not None for v in rows.values())
    summary = document["summary"]
    require((summary["expected_seconds"], summary["recorded_seconds"], summary["valid_seconds"])
            == (end - start, len(rows), valid), "Chart summary and history disagree")
    missing = [t for t in range(start, end) if t not in rows]
    return dict(recorded=len(rows), valid=valid, missing=len(missing),
                first_gap=missing[0] if missing else None, unavailable=len(rows) - valid,
                dropped_total=document["meta"].get("dropped_samples"))


def pod_identities(namespace):
    raw = subprocess.check_output(
        ["kubectl", "-n", namespace, "get", "pods", "-l", "app in (core,recorder)", "-o", "json"],
        timeout=20)
    result = {}
    for pod in json.loads(raw)["items"]:
        meta = pod["metadata"]
        if meta.get("deletionTimestamp"):
            continue
        name = meta["labels"]["app"]
        containers = [c for c in pod["status"].get("containerStatuses", [])
                      if c["name"] == name and c["ready"]]
        require(len(containers) == 1 and name not in result, f"Expected one ready {name}")
        container = containers[0]
        result[name] = dict(uid=meta["uid"], container=container["containerID"],
                            restarts=container["restartCount"], image=container["imageID"])
    require(set(result) == {"core", "recorder"}, "Missing Core or Recorder")
    return result


def check(web, seconds, baseline=None):
    through = time.time()
    first = web.live()
    jpeg, _ = web.get("/snapshot.jpg")
    require(jpeg.startswith(b"\xff\xd8") and cv2.imdecode(
        np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR) is not None, "Invalid snapshot")
    if baseline:
        require(baseline["base"] == web.base, "Different Web endpoints")
    # Wait until the archive covers the instant 'after' started.
    deadline = time.monotonic() + 90
    while True:
        clips = web.json("/api/recordings")
        require(clips, "No completed clips")
        newest = max(clips, key=lambda clip: clip[1])
        if not baseline or newest[1] >= through * 1000:
            break
        require(time.monotonic() < deadline, "Recorder did not finish a new clip")
        time.sleep(5)
    end = newest[1] // 1000
    require(0 <= time.time() - end <= 90, "Stale clip or clock skew")
    start = end - seconds
    if baseline:
        require(end > baseline["checked_at"], "Wait for a clip completed after the baseline")
        require(baseline["clip"] in clips, "Baseline clip disappeared")
        web.playback(baseline["clip"])
        start = baseline["start"]
    require(0 < end - start <= 7200, "Expected a window of up to two hours")
    web.playback(newest)
    history = web.history(start, end)
    # Count integer-second timestamps covered by at least one indexed clip.
    covered = set()
    for left, right in clips:
        covered.update(range(max(start, (left + 999) // 1000), min(end, (right + 999) // 1000)))
    frames = web.live()
    for _ in range(4):
        if frames != first:
            break
        time.sleep(0.75)
        frames = web.live()
    require(frames > first, "Frame counter stalled or reset")
    if baseline:
        require(first > baseline["frames"], "Frame counter did not advance across deployment")
        require(newest[1] > baseline["clip"][1], "Recorder did not advance")
        require(history["dropped_total"] == baseline["dropped_total"], "Drop counter changed")
    return dict(base=web.base, checked_at=int(time.time()), start=start, end=end,
                frames=frames, clip=newest, video_missing=end-start-len(covered),
                archive_seconds=round(web.archive_seconds, 3), **history)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["check", "before", "after"])
    parser.add_argument("url")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--ca", type=Path)
    parser.add_argument("--namespace", choices=("smartlab-prod", "smartlab-staging"),
                        help="Also check Core/Recorder identities using the current kubectl context")
    args = parser.parse_args()
    if (args.mode != "check") != bool(args.baseline):
        parser.error("--baseline is required only for before/after")
    try:
        baseline = json.loads(args.baseline.read_text()) if args.mode == "after" else None
        require(args.mode != "after" or isinstance(baseline, dict) and baseline, "Invalid baseline")
        result = check(Web(args.url, args.ca), args.seconds, baseline)
        if args.namespace:
            result["pods"] = pod_identities(args.namespace)
            result["namespace"] = args.namespace
        print(json.dumps(result))
        if baseline:
            require(baseline.get("namespace") == args.namespace, "Namespace changed")
            require(baseline.get("pods") == result.get("pods"), "Core or Recorder changed")
        require(not any(result[k] for k in ("missing", "unavailable", "video_missing")),
                "Incomplete occupancy or video coverage")
        if args.mode == "before":
            with args.baseline.open("x") as target:
                json.dump(result, target)
    except (OSError, ValueError, KeyError, TypeError, csv.Error, cv2.error, subprocess.SubprocessError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
