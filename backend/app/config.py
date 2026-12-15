"""Runtime configuration read from environment variables only."""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path


def camera_url(value: str | None = None) -> str:
    value = os.environ.get("CAMERA_RTSP_URL", "") if value is None else value
    if not value.startswith(("rtsp://", "rtsps://")):
        raise ValueError("CAMERA_RTSP_URL must be an rtsp:// or rtsps:// URL")
    return value


def _number(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        value = float(raw) if raw else default
    except ValueError:
        raise ValueError(f"{name} must be a number") from None
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    return value


@dataclass(frozen=True)
class Settings:
    camera_url: str
    yolo_url: str
    yolo_key: str
    yolo_timeout: float
    inference_fps: float
    database_path: Path
    recording_path: Path
    host: str = "0.0.0.0"
    port: int = 7474

    @classmethod
    def from_env(cls) -> "Settings":
        timeout = _number("YOLO_API_TIMEOUT", 2.0)
        fps = _number("INFERENCE_FPS", 2.0)
        if timeout <= 0:
            raise ValueError("YOLO_API_TIMEOUT must be positive")
        if not 0 < fps <= 10:
            raise ValueError("INFERENCE_FPS must be in (0, 10]")
        return cls(
            camera_url=camera_url(),
            yolo_url=os.environ.get("YOLO_API_URL", "").strip(),
            yolo_key=os.environ.get("YOLO_API_KEY", "").strip(),
            yolo_timeout=timeout,
            inference_fps=fps,
            database_path=Path(os.environ.get("DATABASE_PATH", "/data/history/history.sqlite3")),
            recording_path=Path(os.environ.get("RECORDING_PATH", "/data/recordings")),
            host=os.environ.get("BIND_HOST", "0.0.0.0"),
            port=int(_number("PORT", 7474)),
        )
