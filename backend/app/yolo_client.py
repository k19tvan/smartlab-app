"""HTTP client for the external YOLO detection API (POST raw JPEG, Bearer auth)."""
from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass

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


class YoloClient:
    """Sends a downscaled frame and maps boxes back to the source resolution."""

    def __init__(self, url: str, api_key: str = "", timeout: float = 2.0, send_width: int = 1280,
                 jpeg_quality: int = 85):
        if not url.startswith(("http://", "https://")):
            raise ValueError("YOLO_API_URL must be an http(s) URL")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("YOLO_API_TIMEOUT must be positive")
        if send_width < 32:
            raise ValueError("send_width is too small")
        self.url, self.api_key, self.timeout = url, api_key, timeout
        self.send_width, self.jpeg_quality = send_width, jpeg_quality
        self.model: str | None = None
        self.imgsz: int | None = None

    def detect(self, image: np.ndarray) -> Detection:
        height, width = image.shape[:2]
        scale = min(1.0, self.send_width / width)
        if scale < 1:
            image = cv2.resize(image, (self.send_width, round(height * scale)), interpolation=cv2.INTER_AREA)
        ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality])
        if not ok:
            raise YoloError("Cannot encode frame")
        headers = {"Content-Type": "image/jpeg"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(self.url, data=encoded.tobytes(), headers=headers, method="POST")
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read(8 * 1024 * 1024))
        except urllib.error.HTTPError as error:
            error.close()
            raise YoloError(f"HTTP {error.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
            raise YoloError(type(error).__name__) from None
        return self.parse(payload, 1 / scale, (time.monotonic() - started) * 1000)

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
