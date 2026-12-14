"""Causal, time-based median: at t use only valid samples in [t-W+1, t]."""
from __future__ import annotations

from collections import deque
from statistics import median

from app.common import second_slot, valid_count


class MovingMedian:
    def __init__(self, window_seconds: int = 5):
        if not isinstance(window_seconds, int) or window_seconds < 1:
            raise ValueError("window_seconds must be a positive integer")
        self.window_seconds = window_seconds
        self._values: deque[tuple[int, float]] = deque()
        self._last_second = -1

    def update(self, timestamp_sec: float, raw_count: float | None) -> float | None:
        second = second_slot(timestamp_sec)
        valid_count(raw_count)
        if second <= self._last_second:
            raise ValueError("Samples must be increasing with at most one sample per second")
        self._last_second = second
        while self._values and self._values[0][0] < second - self.window_seconds + 1:
            self._values.popleft()
        if raw_count is None:
            return None  # A gap stays missing even when earlier samples exist.
        self._values.append((second, raw_count))
        return round(float(median(value for _, value in self._values)), 1)
