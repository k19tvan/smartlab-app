"""A single RTSP capture and inference worker shared by all web viewers."""
from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime

import cv2
import numpy as np

from app.common import TIMEZONE
from app.yolo_client import Detection, YoloError, YoloTimeout
from app.smoother import MovingMedian


@dataclass(frozen=True)
class CapturedFrame:
    image: np.ndarray
    sequence: int
    generation: int
    captured_at: float
    observed_at: str


@dataclass(frozen=True)
class PublishedFrame:
    jpeg: bytes
    captured_at: float
    observed_at: str
    raw_count: int | None = None
    smoothed_count: float | None = None
    inference_ms: float | None = None


def render_preview(frame: np.ndarray, detection: Detection | None, median_count: float | None) -> bytes:
    """Infer on the source image; scale boxes only when rendering the smaller preview."""
    height, width = frame.shape[:2]
    scale = min(1.0, 1280 / width)
    if scale < 1:
        frame = cv2.resize(frame, (1280, round(height * scale)))
    else:
        frame = frame.copy()
    if detection is not None:
        for box in detection.boxes:
            x1, y1, x2, y2 = (round(value * scale) for value in box.xyxy)
            cv2.rectangle(frame, (x1, y1), (x2, y2), (107, 245, 185), 2)
            cv2.putText(frame, f"person {box.confidence:.2f}", (x1, max(16, y1 - 7)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (107, 245, 185), 2)
        height, width = frame.shape[:2]
        cv2.rectangle(frame, (0, height - 44), (width, height), (17, 25, 31), -1)
        median_label = f"{median_count:.1f}" if median_count is not None else "--"
        cv2.putText(frame, f"People: {detection.raw_count}  |  Median 5s: {median_label}",
                    (16, height - 15), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (107, 245, 185), 2)
    ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 82])
    if not ok:
        raise RuntimeError("Cannot encode camera preview")
    return encoded.tobytes()


class LiveCamera:
    max_frame_age = 3.0
    # Reserve 600 ms for frame acquisition, encoding and publishing.
    request_budget = max_frame_age - 0.6
    backoff_base = 1.0

    def __init__(self, url: str, detector=None, inference_fps: float = 5):
        if not math.isfinite(inference_fps) or not 0 < inference_fps <= 10:
            raise ValueError("inference_fps must be in (0, 10]")
        self.url, self.detector, self.inference_fps = url, detector, inference_fps
        self.condition = threading.Condition()
        self.stop = threading.Event()
        self.connected = False
        self.width = self.height = 0
        self.source_fps = 0.0
        self.sequence = self.source_sequence = self.generation = 0
        self.published: PublishedFrame | None = None
        self.latest: CapturedFrame | None = None
        self.inference_state = "loading" if detector is not None else "disabled"
        self._request_ms = None
        self._errors = self._dropped = 0
        self._started = time.monotonic()
        self._median = MovingMedian(5)
        self._median_slot = -1
        self._median_count = None
        self._inference_times: deque[float] = deque(maxlen=30)
        self._next_raw_preview = 0.0
        self._threads = []

    def start(self) -> None:
        self._threads = [threading.Thread(target=self._capture, name="camera-capture", daemon=True)]
        if self.detector is not None:
            self._threads.append(threading.Thread(target=self._infer, name="camera-inference", daemon=True))
        for thread in self._threads:
            thread.start()

    def close(self) -> None:
        self.stop.set()
        with self.condition:
            self.condition.notify_all()
        for thread in self._threads:
            thread.join(timeout=7)

    def receive(self, image: np.ndarray) -> CapturedFrame:
        with self.condition:
            self.source_sequence += 1
            frame = CapturedFrame(image, self.source_sequence, self.generation, time.monotonic(),
                                  datetime.now(TIMEZONE).isoformat())
            # Resume raw video even while a slow HTTP call is still in flight.
            if self.inference_state == "running" and self.snapshot() is None:
                self.inference_state = "degraded"
            self.latest, self.connected = frame, True
            self.height, self.width = image.shape[:2]
            self.condition.notify_all()
            return frame

    def disconnected(self) -> None:
        with self.condition:
            self.connected = False
            self.latest = self.published = None
            self.generation += 1
            self.inference_state = "loading" if self.detector is not None else "disabled"
            self._median = MovingMedian(5)
            self._median_slot, self._median_count = -1, None
            self._inference_times.clear()
            self._next_raw_preview = 0.0
            self._request_ms = None
            self.condition.notify_all()

    def publish(self, frame: CapturedFrame, detection: Detection | None = None) -> bool:
        # Reconnection or a slow result must not revive a stale image/count.
        with self.condition:
            if not self.connected or frame.generation != self.generation or time.monotonic() - frame.captured_at >= self.max_frame_age:
                return False
            if detection is None and self.inference_state == "running":
                return False
            median_count = None
            if detection is not None:
                slot = math.floor(frame.captured_at - self._started)
                if slot > self._median_slot:
                    self._median_count = self._median.update(slot, detection.raw_count)
                    self._median_slot = slot
                median_count = self._median_count
        jpeg = render_preview(frame.image, detection, median_count)
        with self.condition:
            if not self.connected or frame.generation != self.generation or time.monotonic() - frame.captured_at >= self.max_frame_age:
                return False
            if detection is None and self.inference_state == "running":
                return False
            # During recovery, raw previews can outrun every inference response.
            if (self.published is not None and frame.captured_at <= self.published.captured_at
                    and (detection is None or self.published.raw_count is not None)):
                return False
            self.published = PublishedFrame(jpeg, frame.captured_at, frame.observed_at,
                                            detection.raw_count if detection is not None else None,
                                            median_count, detection.inference_ms if detection is not None else None)
            self.sequence += 1
            if detection is not None:
                if self.inference_state != "running":
                    self._inference_times.clear()
                self.inference_state = "running"
                self._inference_times.append(time.monotonic())
            self.condition.notify_all()
        return True

    def snapshot(self) -> PublishedFrame | None:
        with self.condition:
            if not self.connected or self.published is None:
                return None
            return self.published if time.monotonic() - self.published.captured_at < self.max_frame_age else None

    def status(self) -> dict:
        with self.condition:
            frame = self.snapshot()
            fresh_capture = self.connected and self.latest is not None and time.monotonic() - self.latest.captured_at < self.max_frame_age
            state = self.inference_state
            if state == "running" and (frame is None or frame.raw_count is None):
                state = "degraded"
            fps = None
            if frame is not None and frame.inference_ms is not None and len(self._inference_times) > 1:
                elapsed = self._inference_times[-1] - self._inference_times[0]
                fps = round((len(self._inference_times) - 1) / elapsed, 1) if elapsed > 0 else None
            return {
                "online": frame is not None, "camera_online": fresh_capture,
                "width": self.width, "height": self.height, "source_fps": self.source_fps,
                "frames_published": self.sequence,
                "frame_age_seconds": round(time.monotonic() - frame.captured_at, 2) if frame else None,
                "observed_at": frame.observed_at if frame else None,
                "raw_count": frame.raw_count if frame else None,
                "smoothed_count": frame.smoothed_count if frame else None,
                "inference_ms": round(frame.inference_ms, 1) if frame and frame.inference_ms is not None else None,
                "inference_fps": fps, "inference_fps_limit": self.inference_fps,
                "yolo_request_ms": self._request_ms,
                "yolo_encode_ms": getattr(self.detector, "encode_ms", None),
                "yolo_http_ms": getattr(self.detector, "http_ms", None),
                "yolo_request_bytes": getattr(self.detector, "request_bytes", None),
                "yolo_jpeg_quality": getattr(self.detector, "sent_quality", None),
                "yolo_timeouts_total": getattr(self.detector, "timeouts", 0),
                "yolo_compact_requests_total": getattr(self.detector, "compact_requests", 0),
                "inference_errors_total": self._errors, "inference_dropped_total": self._dropped,
                "inference_state": state, "median_window_seconds": 5,
                "model": getattr(self.detector, "model", None),
                "imgsz": getattr(self.detector, "imgsz", None),
            }

    def _capture(self) -> None:
        while not self.stop.is_set():
            capture = None
            try:
                capture = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG, [
                    cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000, cv2.CAP_PROP_READ_TIMEOUT_MSEC, 5000])
                if capture.isOpened():
                    fps = capture.get(cv2.CAP_PROP_FPS)
                    with self.condition:
                        self.source_fps = fps if math.isfinite(fps) and 0 < fps < 1000 else 0
                while capture.isOpened() and not self.stop.is_set():
                    ok, image = capture.read()
                    if not ok or image is None:
                        break
                    frame = self.receive(image)
                    if self.inference_state != "running" and time.monotonic() >= self._next_raw_preview:
                        self._next_raw_preview = time.monotonic() + 0.1
                        self.publish(frame)
            except Exception:
                print("Camera read failed; reconnecting", flush=True)
            finally:
                if capture is not None:
                    capture.release()
                self.disconnected()
            self.stop.wait(2)

    def _infer(self) -> None:
        previous_sequence, next_run, failures = -1, 0.0, 0
        while not self.stop.is_set():
            self.stop.wait(max(0, next_run - time.monotonic()))
            with self.condition:
                self.condition.wait_for(lambda: self.stop.is_set() or (
                    self.connected and self.latest is not None and self.latest.sequence != previous_sequence), timeout=1)
                if self.stop.is_set():
                    return
                frame = self.latest
                if frame is None or frame.sequence == previous_sequence:
                    continue
                previous_sequence = frame.sequence
            if time.monotonic() - frame.captured_at >= self.max_frame_age:
                continue
            started = time.monotonic()
            try:
                detection = self.detector.detect(frame.image)
            except Exception as error:
                with self.condition:
                    self._errors += 1
                    if frame.generation != self.generation:
                        continue
                    failures += 1
                    self._request_ms = round((time.monotonic() - started) * 1000, 1)
                    self.inference_state = "degraded"
                    if self.published is not None and self.published.raw_count is not None:
                        self.published = None
                    self.condition.notify_all()
                # A timeout has already consumed most of a frame lifetime. Try
                # the newest frame at the next FPS slot. Keep backoff on 429,
                # other failures and repeated timeouts. Never replay a POST.
                delay = min(30, self.backoff_base * 2 ** min(failures - 1, 5))
                if isinstance(error, YoloTimeout) and failures == 1:
                    delay = 0
                next_run = max(started + 1 / self.inference_fps, time.monotonic() + delay)
                if failures == 1 or failures % 10 == 0:
                    detail = error if isinstance(error, YoloError) else type(error).__name__
                    print(f"YOLO API call failed ({failures}): {detail}", flush=True)
                continue
            finished = time.monotonic()
            next_run = started + 1 / self.inference_fps
            accepted = self.publish(frame, detection)
            with self.condition:
                if frame.generation == self.generation:
                    self._request_ms = round((finished - started) * 1000, 1)
                if not accepted:
                    self._dropped += 1
                    continue
            if failures:
                print("YOLO API recovered", flush=True)
            failures = 0
