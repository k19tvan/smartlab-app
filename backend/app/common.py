"""Small shared helpers; importing aggregation never loads a neural network."""
from __future__ import annotations

import csv
import math
from datetime import datetime
from pathlib import Path
from typing import Iterable, Mapping
from zoneinfo import ZoneInfo

TIMEZONE = ZoneInfo("Asia/Ho_Chi_Minh")
RAW_FIELDS = ["frame_idx", "timestamp_sec", "observed_at", "raw_count", "quality_status", "inference_ms", "boxes_json"]
SMOOTHED_FIELDS = RAW_FIELDS + ["smoothed_count"]


def parse_start_time(value: str | None) -> datetime | None:
    if not value:
        return None
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        result = result.replace(tzinfo=TIMEZONE)
    return result.astimezone(TIMEZONE)


def second_slot(timestamp: float) -> int:
    if not math.isfinite(timestamp) or timestamp < 0:
        raise ValueError("timestamp_sec must be finite and non-negative")
    return math.floor(timestamp)


def valid_count(value: float | None) -> float | None:
    if value is not None and (not math.isfinite(value) or value < 0):
        raise ValueError("Counts must be finite and non-negative, or missing")
    return value


def write_csv(path: Path, fields: list[str], rows: Iterable[Mapping]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
