"""Archive the camera's H.264 stream as independently playable ~30 s MP4 clips.

Runs on its own RTSP connection, so clips keep being written while the YOLO API is down.
Only finished clips are published into RECORDING_PATH; partial files stay in .pending.
"""
import csv
import fcntl
import os
import re
import subprocess
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path

ROOT = Path(os.environ.get("RECORDING_PATH", "/data/recordings"))
RETENTION_MS = 72 * 3600 * 1000
SEGMENT_SECONDS = 30
NAME = re.compile(r"(\d{13})-(\d{13})\.mp4")
PART = re.compile(r"part-\d+\.mp4")


def prune(root, now_ms):
    cutoff = now_ms - RETENTION_MS
    failures = Counter()
    for path in root.glob("*.mp4"):
        match = NAME.fullmatch(path.name)
        if match and int(match[2]) <= cutoff:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                # Retry on the next scan without blocking other expired clips.
                failures[type(exc).__name__] += 1
    if failures:
        print("Retention delete failures", dict(failures), flush=True)


def cleanup():
    while True:
        try:
            prune(ROOT, time.time_ns() // 1000000)
        except OSError as exc:
            print(f"Retention: {type(exc).__name__}", flush=True)
        time.sleep(60)


def camera_url():
    url = os.environ.get("CAMERA_RTSP_URL", "")
    if not url.startswith(("rtsp://", "rtsps://")):
        raise SystemExit("CAMERA_RTSP_URL must be an rtsp:// or rtsps:// URL")
    if any(c in url for c in "'\r\n"):
        raise SystemExit("Unsupported camera URL quoting")
    return url


def record(url, work):
    # The URL goes through a file descriptor to keep credentials out of process listings.
    with tempfile.TemporaryFile(mode="w+") as source:
        source.write(f"ffconcat version 1.0\nfile '{url}'\noption rtsp_transport tcp\noption timeout 10000000\n")
        source.seek(0)
        command = ["ffmpeg", "-nostdin", "-loglevel", "quiet", "-protocol_whitelist",
                   "file,rtsp,tcp,udp,rtp", "-f", "concat", "-safe", "0", "-i",
                   f"/proc/self/fd/{source.fileno()}", "-map", "0:v:0", "-c:v", "copy",
                   "-f", "segment", "-segment_time", str(SEGMENT_SECONDS), "-reset_timestamps", "1",
                   "-segment_list", "pipe:1", "-segment_list_type", "csv", "part-%08d.mp4"]
        with subprocess.Popen(command, cwd=work, pass_fds=(source.fileno(),),
                              stdout=subprocess.PIPE, text=True) as process:
            origin = None
            for filename, begin, finish in csv.reader(process.stdout):
                start, end = round(float(begin) * 1000), round(float(finish) * 1000)
                if origin is None:
                    origin = time.time_ns() // 1000000 - end
                if end > start and PART.fullmatch(filename):
                    os.replace(work / filename, ROOT / f"{origin + start}-{origin + end}.mp4")
            return process.wait()


def main():
    url = camera_url()
    ROOT.mkdir(parents=True, exist_ok=True)
    lock = (ROOT / ".writer.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    work = ROOT / ".pending"
    work.mkdir(exist_ok=True)
    threading.Thread(target=cleanup, daemon=True).start()
    while True:
        for partial in work.glob("part-*.mp4"):
            partial.unlink()
        code = record(url, work)
        print(f"FFmpeg exited with {code}; reconnecting in 5 s", flush=True)
        time.sleep(5)


if __name__ == "__main__":
    main()
