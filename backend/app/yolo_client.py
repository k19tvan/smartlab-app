"""HTTP client for the external YOLO detection API (POST raw JPEG, Bearer auth)."""
from __future__ import annotations

import http.client
import json
import math
import socket
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from urllib.parse import urlsplit

import cv2
import numpy as np


@dataclass(frozen=True)
class PersonBox:
    xyxy: tuple[float, float, float, float]
    confidence: float
    class_id: int = 0


@dataclass(frozen=True)
class Detection:
    boxes: tuple[PersonBox, ...]
    inference_ms: float

    @property
    def raw_count(self) -> int:
        return len(self.boxes)

    def box_records(self) -> list[dict]:
        return [asdict(box) for box in self.boxes]


class YoloError(RuntimeError):
    pass


class YoloTimeout(YoloError):
    """The next attempt must use a fresh frame and a new connection."""


class YoloClient:
    """Sends a downscaled frame and maps boxes back to the source resolution."""

    # Two consecutive slow calls can exhaust the three-second preview lifetime.
    slow_seconds = 1.25
    recovery_seconds = 1.0
    recovery_samples = 8
    compact_quality = 60

    def __init__(self, url: str, api_key: str = "", timeout: float = 2.0, send_width: int = 1280,
                 jpeg_quality: int = 85):
        if not url.startswith(("http://", "https://")):
            raise ValueError("YOLO_API_URL must be an http(s) URL")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("YOLO_API_TIMEOUT must be positive")
        if send_width < 32:
            raise ValueError("send_width is too small")
        endpoint = urlsplit(url)
        if not endpoint.hostname or endpoint.username is not None or endpoint.fragment:
            raise ValueError("Expected a YOLO endpoint without embedded credentials or fragment")
        self.url, self.api_key, self.timeout = url, api_key, timeout
        # A single inference worker owns this connection. HTTP/1.0 peers and
        # explicit Connection: close responses reconnect on the next request.
        connection = http.client.HTTPSConnection if endpoint.scheme == "https" else http.client.HTTPConnection
        self._http = connection(endpoint.hostname, endpoint.port, timeout=timeout)
        self._target = endpoint.path or "/"
        if endpoint.query:
            self._target += "?" + endpoint.query
        # Respect existing proxy routing. Only pool direct connections.
        self._via_proxy = bool(urllib.request.getproxies().get(endpoint.scheme)
                               and not urllib.request.proxy_bypass(endpoint.netloc))
        self._last_response = 0.0
        self.send_width, self.jpeg_quality = send_width, jpeg_quality
        self._compact_remaining = 0
        self.timeouts = self.compact_requests = 0
        self.request_bytes = self.encode_ms = self.http_ms = None
        self.sent_quality = None
        self.model: str | None = None
        self.imgsz: int | None = None

    def close(self) -> None:
        self._http.close()

    def _exchange(self, body: bytes, headers: dict[str, str]):
        if self._via_proxy:
            request = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
            return urllib.request.urlopen(request, timeout=self.timeout)
        self._http.request("POST", self._target, body=body, headers=headers)
        return self._http.getresponse()

    def _read(self, body: bytes, headers: dict[str, str]) -> dict:
        with self._exchange(body, headers) as response:
            if response.status != 200:
                raise YoloError(f"HTTP {response.status}")
            limit = 8 * 1024 * 1024
            data = response.read(limit + 1)
            if len(data) > limit or response.length:
                raise YoloError("Oversized or incomplete detection response")
            return json.loads(data)

    def _direct(self, body: bytes, headers: dict[str, str]) -> dict:
        # A socket timeout on its own restarts on every successful read. Bound
        # upload, response headers and body together, including trickling peers.
        deadline = time.monotonic() + self.timeout
        if self._http.sock is None:
            self._http.connect()
        sock = self._http.sock
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError

        def interrupt():
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # Already closed by the server.

        timer = threading.Timer(remaining, interrupt)
        timer.start()
        try:
            return self._read(body, headers)
        finally:
            # Never let an old deadline close the next keep-alive request.
            timer.cancel()
            timer.join()
            if time.monotonic() >= deadline:
                raise TimeoutError

    def _post(self, body: bytes) -> dict:
        headers = {"Content-Type": "image/jpeg"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        # Avoid racing the lab gateway's idle timeout after a camera interruption.
        if time.monotonic() - self._last_response >= 4:
            self.close()
        try:
            payload = self._read(body, headers) if self._via_proxy else self._direct(body, headers)
        except TimeoutError:
            self.close()
            raise YoloTimeout("TimeoutError") from None
        except urllib.error.HTTPError as error:
            error.close()
            raise YoloError(f"HTTP {error.code}") from None
        except YoloError:
            self.close()
            raise
        except (http.client.HTTPException, OSError, ValueError) as error:
            # Do not replay POSTs after a disconnect or log credentials.
            self.close()
            raise YoloError(type(error).__name__) from None
        self._last_response = time.monotonic()
        return payload

    def _update_quality(self, elapsed: float) -> None:
        if elapsed >= self.slow_seconds:
            self._compact_remaining = self.recovery_samples
        elif self._compact_remaining:
            if elapsed <= self.recovery_seconds:
                self._compact_remaining -= 1
            else:
                self._compact_remaining = self.recovery_samples

    def detect(self, image: np.ndarray) -> Detection:
        began = time.monotonic()
        height, width = image.shape[:2]
        scale = min(1.0, self.send_width / width)
        if scale < 1:
            image = cv2.resize(image, (self.send_width, round(height * scale)), interpolation=cv2.INTER_AREA)
        # Preserve the input dimensions and coordinate mapping during congestion.
        quality = min(self.jpeg_quality, self.compact_quality) if self._compact_remaining else self.jpeg_quality
        ok, encoded = cv2.imencode(".jpg", image, [
            cv2.IMWRITE_JPEG_QUALITY, quality, cv2.IMWRITE_JPEG_OPTIMIZE, 1,
        ])
        if not ok:
            raise YoloError("Cannot encode frame")
        body = encoded.tobytes()
        started = time.monotonic()
        self.encode_ms = round((started - began) * 1000, 1)
        self.request_bytes = len(body)
        self.sent_quality = quality
        self.compact_requests += int(quality < self.jpeg_quality)
        try:
            payload = self._post(body)
        except YoloTimeout:
            self.timeouts += 1
            self._compact_remaining = self.recovery_samples
            raise
        finally:
            elapsed = time.monotonic() - started
            self.http_ms = round(elapsed * 1000, 1)
        result = self.parse(payload, 1 / scale, elapsed * 1000)
        self._update_quality(elapsed)
        return result

    def parse(self, payload: dict, factor: float = 1.0, round_trip_ms: float = 0.0) -> Detection:
        """Convert the provider's JSON; boxes are in the coordinates of the image that was sent."""
        if not isinstance(payload, dict) or not isinstance(payload.get("boxes"), list):
            raise YoloError("Unexpected response shape")
        # Count covers all returned boxes before the person-only filter.
        count = payload.get("count", len(payload["boxes"]))
        if type(count) is not int or count != len(payload["boxes"]):
            raise YoloError("Inconsistent detection count")
        boxes = []
        for item in payload["boxes"]:
            if not isinstance(item, dict) or type(item.get("class_id")) is not int or item["class_id"] < 0:
                raise YoloError("Malformed class")
            xyxy, confidence = item.get("xyxy"), item.get("confidence")
            if (not isinstance(xyxy, list) or len(xyxy) != 4 or not all(
                    type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in xyxy)
                    or xyxy[2] <= xyxy[0] or xyxy[3] <= xyxy[1]
                    or type(confidence) not in (int, float) or not 0 <= confidence <= 1):
                raise YoloError("Malformed box")
            if item["class_id"] != 0:
                continue
            boxes.append(PersonBox(tuple(float(v) * factor for v in xyxy), float(confidence), 0))
        model = payload.get("model")
        if isinstance(model, str):
            self.model = model
        latency = payload.get("inference_ms")
        if not isinstance(latency, (int, float)) or isinstance(latency, bool) or not math.isfinite(latency) or latency < 0:
            latency = round_trip_ms
        return Detection(tuple(boxes), float(latency))
