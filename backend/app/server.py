"""SmartLab core: one RTSP capture, one YOLO API client, many browser viewers."""
from __future__ import annotations

import json
import os
import re
import signal
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

os.environ.setdefault("OPENCV_FFMPEG_LOGLEVEL", "-8")
os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
# TCP is what the camera expects across VPN/NAT; applies to OpenCV's FFmpeg capture.
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")

from app import recordings
from app.config import Settings
from app.history import HistoryRecorder, HistoryStore
from app.live_camera import LiveCamera
from app.yolo_client import YoloClient


class ViewerServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, camera, history=None, recording_root="/data/recordings"):
        super().__init__(address, Handler)
        self.camera = camera
        self.history = history
        self.recording_root = Path(recording_root)
        self.stream_slots = threading.BoundedSemaphore(16)
        self.history_slots = threading.BoundedSemaphore(2)


def metrics_text(status: dict, history=None, recording_root=None) -> bytes:
    def number(value):
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else "NaN"

    lines = [
        ("smartlab_camera_online", int(bool(status["camera_online"]))),
        ("smartlab_frame_online", int(bool(status["online"]))),
        ("smartlab_frame_age_seconds", number(status["frame_age_seconds"])),
        ("smartlab_frames_published_total", status["frames_published"]),
        ("smartlab_inference_up", int(status["inference_state"] == "running"
                                       and status["online"] and status["raw_count"] is not None)),
        ("smartlab_yolo_request_ms", number(status["yolo_request_ms"])),
        ("smartlab_yolo_encode_ms", number(status.get("yolo_encode_ms"))),
        ("smartlab_yolo_http_ms", number(status.get("yolo_http_ms"))),
        ("smartlab_yolo_request_bytes", number(status.get("yolo_request_bytes"))),
        ("smartlab_yolo_jpeg_quality", number(status.get("yolo_jpeg_quality"))),
        ("smartlab_yolo_timeouts_total", status.get("yolo_timeouts_total", 0)),
        ("smartlab_yolo_compact_requests_total", status.get("yolo_compact_requests_total", 0)),
        ("smartlab_inference_errors_total", status["inference_errors_total"]),
        ("smartlab_inference_dropped_total", status["inference_dropped_total"]),
        ("smartlab_inference_fps", number(status["inference_fps"])),
        ("smartlab_people_count", number(status["raw_count"])),
        ("smartlab_inference_ms", number(status["inference_ms"])),
        ("smartlab_history_pending_samples", history.pending_samples if history else 0),
        ("smartlab_history_dropped_samples_total", history.dropped_samples if history else 0),
        ("smartlab_history_write_error", int(history is not None and history.last_error is not None)),
    ]
    if recording_root is not None:
        now = time.time_ns() // 1000000
        clips = recordings.clips(recording_root, now)
        age = max(0, now - clips[-1][1]) / 1000 if clips else "NaN"
        lines.extend([("smartlab_recording_clips", len(clips)), ("smartlab_last_clip_age_seconds", age)])
    return ("".join(f"{name} {value}\n" for name, value in lines)).encode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, code, mime, body):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try:
            self.serve()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def serve(self):
        camera = self.server.camera
        path = urlsplit(self.path).path
        if path == "/livez":
            self.reply(200, "application/json", b'{"live":true}')
        elif path == "/readyz":
            history = self.server.history
            ready = history is not None and history.last_error is None
            self.reply(200 if ready else 503, "application/json",
                       json.dumps({"ready": ready}).encode())
        elif path == "/metrics":
            self.reply(200, "text/plain; version=0.0.4", metrics_text(
                camera.status(), self.server.history, self.server.recording_root))
        elif path == "/api/recordings":
            self.reply(200, "application/json", json.dumps(
                recordings.clips(self.server.recording_root, time.time_ns() // 1000000)).encode())
        elif path.startswith("/recordings/"):
            self.recording(path.removeprefix("/recordings/"))
        elif path == "/api/status":
            status = camera.status()
            if self.server.history is not None:
                history = self.server.history
                status["history"] = {"writer_status": history.writer_status,
                                     "last_commit_at": history.last_commit_at,
                                     "write_error": history.last_error is not None}
            self.reply(200, "application/json", json.dumps(status).encode())
        elif path in ("/api/history", "/api/history/meta", "/api/history/rows", "/api/history/export.csv"):
            self.history(path)
        elif path == "/snapshot.jpg":
            frame = camera.snapshot()
            self.reply(200 if frame else 503, "image/jpeg" if frame else "text/plain",
                       frame.jpeg if frame else b"No fresh camera frame available")
        elif path == "/stream.mjpg":
            self.stream()
        else:
            self.reply(404, "text/plain", b"Not found")

    def recording(self, name):
        match = recordings.NAME.fullmatch(name)
        if not match or int(match[2]) <= time.time_ns() // 1000000 - recordings.RETENTION_MS:
            return self.reply(404, "text/plain", b"Clip unavailable")
        try:
            stream = (self.server.recording_root / name).open("rb")
        except FileNotFoundError:
            return self.reply(404, "text/plain", b"Clip unavailable")
        with stream:
            size = os.fstat(stream.fileno()).st_size
            first, last = 0, size - 1
            requested = self.headers.get("Range")
            if requested is not None:
                span = re.fullmatch(r"bytes=(\d{0,16})-(\d{0,16})", requested)
                if span and span[1]:
                    first = int(span[1])
                    last = min(last, int(span[2])) if span[2] else last
                elif span and span[2]:
                    first = max(0, size - int(span[2]))
                else:
                    first = size
                if first > last:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
            self.send_response(206 if requested else 200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("Content-Length", str(last - first + 1))
            if requested:
                self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
            self.end_headers()
            stream.seek(first)
            remaining = last - first + 1
            while remaining:
                chunk = stream.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def history(self, path):
        store = self.server.history
        if store is None:
            self.reply(503, "application/json", b'{"error":"History is not enabled"}')
            return
        if not self.server.history_slots.acquire(blocking=False):
            self.reply(429, "application/json", b'{"error":"History is busy; retry shortly"}')
            return
        export_started = False
        try:
            if len(self.path) > 2048:
                raise ValueError("Query is too long")
            query = parse_qs(urlsplit(self.path).query, max_num_fields=10)

            def integer(name, default):
                if name not in query:
                    return default
                if len(query[name]) != 1 or len(query[name][0]) > 12:
                    raise ValueError("Invalid query parameter")
                return int(query[name][0])

            if path == "/api/history/meta":
                result = store.meta()
            else:
                end = min(integer("end", int(time.time()) + 1), int(time.time()) + 1)
                start = integer("start", max(0, end - 3600))
                store.validate_range(start, end)
                if path == "/api/history/export.csv":
                    self.connection.settimeout(15)
                    export_started = True
                    self.send_response(200)
                    self.send_header("Content-Type", "text/csv; charset=utf-8")
                    self.send_header("Content-Disposition", f'attachment; filename="smartlab-history-{start}-{end}.csv"')
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    for chunk in store.csv_chunks(start, end):
                        self.wfile.write(chunk)
                    return
                if path == "/api/history/rows":
                    result = store.rows(start, end, integer("before", None), integer("limit", 50))
                else:
                    result = store.query(start, end, integer("max_points", 1000))
            self.reply(200, "application/json; charset=utf-8", json.dumps(result, ensure_ascii=False, allow_nan=False).encode())
        except (ValueError, TypeError):
            if not export_started:
                self.reply(400, "application/json", b'{"error":"Invalid history range or parameters"}')
            else:
                self.close_connection = True
        except sqlite3.Error:
            if not export_started:
                self.reply(503, "application/json", b'{"error":"History storage is temporarily unavailable"}')
            else:
                self.close_connection = True
        finally:
            self.server.history_slots.release()

    def stream(self):
        if not self.server.stream_slots.acquire(blocking=False):
            self.reply(503, "text/plain", b"Viewer capacity reached; retry shortly")
            return
        camera = self.server.camera
        try:
            self.connection.settimeout(15)
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            sequence = -1
            while not camera.stop.is_set():
                with camera.condition:
                    camera.condition.wait_for(lambda: camera.stop.is_set() or camera.sequence != sequence, timeout=5)
                    frame = camera.snapshot()
                    if camera.stop.is_set() or frame is None:
                        return
                    if camera.sequence == sequence:
                        continue
                    sequence = camera.sequence
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                 + str(len(frame.jpeg)).encode() + b"\r\n\r\n" + frame.jpeg + b"\r\n")
                self.wfile.flush()
        finally:
            self.server.stream_slots.release()


def main():
    settings = Settings.from_env()
    detector = None
    if settings.yolo_url:
        detector = YoloClient(settings.yolo_url, settings.yolo_key,
                              min(settings.yolo_timeout, LiveCamera.request_budget))
    else:
        print("YOLO_API_URL is empty; running as a raw camera viewer", flush=True)
    camera = history = recorder = server = None
    try:
        camera = LiveCamera(settings.camera_url, detector, settings.inference_fps)
        history = HistoryStore(settings.database_path)
        server = ViewerServer((settings.host, settings.port), camera, history, settings.recording_path)
        camera.start()
        recorder = HistoryRecorder(history, camera.status)
        recorder.start()
        print(f"SmartLab core listening on port {settings.port}; "
              f"inference limit={settings.inference_fps:g} FPS", flush=True)

        def shutdown(*_):
            threading.Thread(target=server.shutdown, daemon=True).start()

        signal.signal(signal.SIGTERM, shutdown)
        signal.signal(signal.SIGINT, shutdown)
        server.serve_forever(poll_interval=0.25)
    except Exception as error:
        print(f"Core failed: {type(error).__name__}: {error}", flush=True)
        raise SystemExit(1) from None
    finally:
        history_stopped = True
        if recorder is not None:
            try:
                recorder.close()
            except RuntimeError:
                history_stopped = False
        if camera is not None:
            camera.close()
        if detector is not None:
            detector.close()
        if server is not None:
            server.server_close()
        if history is not None and history_stopped:
            history.close()


if __name__ == "__main__":
    main()
