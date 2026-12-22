"""Durable 1 Hz occupancy history, rollups and analysis without ML dependencies.

One process owns the database. Rollback journaling is deliberate: project output
is on shared storage, where SQLite WAL's shared-memory protocol is unsuitable.
"""
from __future__ import annotations

import csv
import fcntl
import io
import json
import math
import sqlite3
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

STEPS = (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 21600, 86400)
ROLLUPS = (60, 3600, 86400)
FIELDS = ("n", "valid", "raw_sum", "minimum", "maximum", "smooth_sum", "smooth_n", "occupied", "latency_sum", "latency_n")
RAW_STATS = """COUNT(*) n, COUNT(raw_count) valid, COALESCE(SUM(raw_count),0) raw_sum,
MIN(raw_count) minimum, MAX(raw_count) maximum,
COALESCE(SUM(smoothed_count),0) smooth_sum, COUNT(smoothed_count) smooth_n,
COALESCE(SUM(raw_count>0),0) occupied,
COALESCE(SUM(inference_ms),0) latency_sum, COUNT(inference_ms) latency_n"""
ROLLUP_STATS = ", ".join(
    f"{'MIN' if name == 'minimum' else 'MAX' if name == 'maximum' else 'SUM'}({name}) {name}"
    for name in FIELDS)
COLUMNS = "ts, observed_at, raw_count, smoothed_count, inference_ms, state, source"


def iso(ts: int | float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def timestamp(value: str) -> int:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Timestamp must include a timezone")
    return math.floor(parsed.timestamp())


def finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def observation(ts: int, status: dict) -> tuple:
    count = status.get("raw_count")
    valid = status.get("online") is True and status.get("inference_state") == "running" and type(count) is int and count >= 0
    if valid:
        state = "ok"
    elif not status.get("camera_online"):
        state = "offline"
    else:
        state = "no_detection"
    median, latency = status.get("smoothed_count"), status.get("inference_ms")
    return (ts, status.get("observed_at"), count if valid else None,
            float(median) if valid and finite(median) else None,
            float(latency) if valid and finite(latency) else None, state, "live")


def empty_stats() -> dict:
    return {name: None if name in ("minimum", "maximum") else 0 for name in FIELDS}


def merge(target: dict, source: dict) -> None:
    for name in FIELDS:
        value = source[name]
        if name in ("minimum", "maximum"):
            if value is not None:
                target[name] = value if target[name] is None else (min if name == "minimum" else max)(target[name], value)
        else:
            target[name] += value or 0


class HistoryStore:
    """Serialized connection and persistent aggregates; raw samples never expire."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = None
        self.writer_status = "idle"
        self.pending_samples = 0
        self.dropped_samples = 0
        self.last_commit_at = None
        self.last_error = None
        self.import_state = {"status": "idle"}
        self._owner = self.path.with_suffix(".lock").open("a+")
        try:
            fcntl.flock(self._owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.db = sqlite3.connect(self.path, timeout=5, check_same_thread=False)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA busy_timeout=5000")
            self.db.execute("PRAGMA journal_mode=DELETE")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA foreign_keys=ON")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise RuntimeError("Unsupported history schema version")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS observations (
                    ts INTEGER PRIMARY KEY, observed_at TEXT, raw_count INTEGER,
                    smoothed_count REAL, inference_ms REAL, state TEXT NOT NULL,
                    source TEXT NOT NULL,
                    CHECK(raw_count IS NULL OR (raw_count >= 0 AND typeof(raw_count)='integer')),
                    CHECK(smoothed_count IS NULL OR smoothed_count >= 0),
                    CHECK(inference_ms IS NULL OR inference_ms >= 0),
                    CHECK(source IN ('live','monitor'))
                );
                CREATE TABLE IF NOT EXISTS rollups (
                    step INTEGER NOT NULL, bucket INTEGER NOT NULL,
                    n INTEGER NOT NULL, valid INTEGER NOT NULL, raw_sum REAL NOT NULL,
                    minimum INTEGER, maximum INTEGER, smooth_sum REAL NOT NULL,
                    smooth_n INTEGER NOT NULL, occupied INTEGER NOT NULL,
                    latency_sum REAL NOT NULL, latency_n INTEGER NOT NULL,
                    PRIMARY KEY(step,bucket)
                );
                CREATE TABLE IF NOT EXISTS hour_counts (
                    bucket INTEGER NOT NULL, count INTEGER NOT NULL, n INTEGER NOT NULL,
                    PRIMARY KEY(bucket,count)
                );
                CREATE TABLE IF NOT EXISTS imports (
                    name TEXT PRIMARY KEY, sha256 TEXT NOT NULL, imported_at TEXT NOT NULL,
                    inserted INTEGER NOT NULL
                );
            """)
            if version == 0:
                self.db.execute("PRAGMA user_version=1")
        except Exception:
            if self.db is not None:
                self.db.close()
            self._owner.close()
            raise

    def close(self) -> None:
        with self.lock:
            if self.db is not None:
                self.db.close()
                self.db = None
            self._owner.close()

    def _insert(self, row: tuple) -> bool:
        ts, observed_at, raw, median, latency, state, source = row
        if source not in ("live", "monitor") or not isinstance(state, str) or not state:
            raise ValueError("Invalid observation source or state")
        if type(ts) is not int or ts < 0 or (raw is not None and (type(raw) is not int or raw < 0)):
            raise ValueError("Invalid timestamp or raw count")
        if any(value is not None and not finite(value) for value in (median, latency)):
            raise ValueError("Invalid numeric observation")
        if raw is None and (median is not None or latency is not None):
            raise ValueError("Missing counts cannot have derived measurements")
        inserted = self.db.execute(f"INSERT OR IGNORE INTO observations ({COLUMNS}) VALUES (?,?,?,?,?,?,?)", row).rowcount
        if not inserted:
            previous = self.db.execute("SELECT source FROM observations WHERE ts=?", (ts,)).fetchone()
            if source != "live" or previous[0] == "live":
                return False
            # Live results take precedence over an imported periodic check.
            self.db.execute("UPDATE observations SET observed_at=?,raw_count=?,smoothed_count=?,inference_ms=?,state=?,source=? WHERE ts=?",
                            (observed_at, raw, median, latency, state, source, ts))
            for step in ROLLUPS:
                bucket = ts // step * step
                self.db.execute("DELETE FROM rollups WHERE step=? AND bucket=?", (step, bucket))
                self.db.execute(f"INSERT INTO rollups SELECT ?,?,{RAW_STATS} FROM observations WHERE ts>=? AND ts<?",
                                (step, bucket, bucket, bucket + step))
            bucket = ts // 3600 * 3600
            self.db.execute("DELETE FROM hour_counts WHERE bucket=?", (bucket,))
            self.db.execute("INSERT INTO hour_counts SELECT ?,raw_count,COUNT(*) FROM observations WHERE ts>=? AND ts<? AND raw_count IS NOT NULL GROUP BY raw_count",
                            (bucket, bucket, bucket + 3600))
            return True
        stats = (1, int(raw is not None), raw or 0, raw, raw, median or 0, int(median is not None),
                 int(raw is not None and raw > 0), latency or 0, int(latency is not None))
        assignments = []
        for name in FIELDS:
            if name in ("minimum", "maximum"):
                fn = "MIN" if name == "minimum" else "MAX"
                assignments.append(f"{name}=CASE WHEN {name} IS NULL THEN excluded.{name} WHEN excluded.{name} IS NULL THEN {name} ELSE {fn}({name},excluded.{name}) END")
            else:
                assignments.append(f"{name}={name}+excluded.{name}")
        for step in ROLLUPS:
            self.db.execute("INSERT INTO rollups VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(step,bucket) DO UPDATE SET " + ",".join(assignments),
                            (step, ts // step * step, *stats))
        if raw is not None:
            self.db.execute("INSERT INTO hour_counts VALUES (?,?,1) ON CONFLICT(bucket,count) DO UPDATE SET n=n+1", (ts // 3600 * 3600, raw))
        return True

    def append(self, row: tuple) -> bool:
        return bool(self.append_many([row]))

    def append_many(self, rows: Iterable[tuple]) -> int:
        """Commit a backlog atomically, including its rollups."""
        with self.lock, self.db:
            changed = sum(self._insert(row) for row in rows)
        self.last_commit_at = time.time()
        self.last_error = None
        return changed

    def meta(self) -> dict:
        with self.lock:
            first = self.db.execute("SELECT ts FROM observations ORDER BY ts LIMIT 1").fetchone()
            last = self.db.execute("SELECT ts FROM observations ORDER BY ts DESC LIMIT 1").fetchone()
            counts = self.db.execute("SELECT COALESCE(SUM(n),0),COALESCE(SUM(valid),0) FROM rollups WHERE step=86400").fetchone()
            imported = self.db.execute("SELECT COALESCE(SUM(inserted),0) FROM imports").fetchone()[0]
            return {"first_ts": first[0] if first else None, "last_ts": last[0] if last else None,
                    "sample_count": counts[0], "valid_count": counts[1], "imported_samples": imported,
                    "sample_seconds": 1, "retention": "all", "timezone": "Asia/Ho_Chi_Minh",
                    "pending_samples": self.pending_samples, "dropped_samples": self.dropped_samples,
                    "writer_status": self.writer_status, "last_commit_at": self.last_commit_at,
                    "write_error": self.last_error is not None,
                    "monitor_import": dict(self.import_state)}

    @staticmethod
    def validate_range(start: int, end: int) -> None:
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= 4102444800:
            raise ValueError("Invalid time range; expected UTC seconds, start < end")

    def _aggregate(self, start: int, end: int, step: int) -> dict[int, dict]:
        base = max((value for value in (1, *ROLLUPS) if value <= step and step % value == 0), default=1)
        result = {}

        def collect(query, parameters):
            for row in self.db.execute(query, parameters):
                merge(result.setdefault(row["bucket"], empty_stats()), dict(row))

        raw_query = f"SELECT (ts/?)*? bucket,{RAW_STATS} FROM observations WHERE ts>=? AND ts<? GROUP BY bucket"
        if base == 1:
            collect(raw_query, (step, step, start, end))
        else:
            first = ((start + base - 1) // base) * base
            last = (end // base) * base
            if first >= last:
                collect(raw_query, (step, step, start, end))
            else:
                collect(raw_query, (step, step, start, first))
                collect(f"SELECT (bucket/?)*? bucket,{ROLLUP_STATS} FROM rollups WHERE step=? AND bucket>=? AND bucket<? GROUP BY (bucket/?)*?",
                        (step, step, base, first, last, step, step))
                collect(raw_query, (step, step, last, end))
        return result

    def _distribution(self, start: int, end: int) -> list[dict]:
        first, last = ((start + 3599) // 3600) * 3600, (end // 3600) * 3600
        counts = {}
        parts = [(start, end)] if first >= last else [(start, first), (last, end)]
        if first < last:
            for count, n in self.db.execute("SELECT count,SUM(n) FROM hour_counts WHERE bucket>=? AND bucket<? GROUP BY count", (first, last)):
                counts[count] = n
        for left, right in parts:
            for count, n in self.db.execute("SELECT raw_count,COUNT(*) FROM observations WHERE ts>=? AND ts<? AND raw_count IS NOT NULL GROUP BY raw_count", (left, right)):
                counts[count] = counts.get(count, 0) + n
        return [{"count": count, "seconds": n} for count, n in sorted(counts.items())]

    def query(self, start: int, end: int, max_points: int = 1000) -> dict:
        self.validate_range(start, end)
        if type(max_points) is not int or not 50 <= max_points <= 2000:
            raise ValueError("max_points must be between 50 and 2000")
        required = (end - start) / (max_points - 2)
        step = next((value for value in STEPS if value >= required), math.ceil(required / 86400) * 86400)
        with self.lock:
            buckets = self._aggregate(start, end, step)
            total = empty_stats()
            points = []
            for bucket in range(start // step * step, end, step):
                stats = buckets.get(bucket, empty_stats())
                merge(total, stats)
                expected = min(end, bucket + step) - max(start, bucket)
                points.append({"ts": max(start, bucket), "end_ts": min(end, bucket + step),
                               "mean": stats["raw_sum"] / stats["valid"] if stats["valid"] else None,
                               "median": stats["smooth_sum"] / stats["smooth_n"] if stats["smooth_n"] else None,
                               "min": stats["minimum"], "max": stats["maximum"],
                               "valid": stats["valid"], "recorded": stats["n"], "expected": expected,
                               "coverage": stats["valid"] / expected})
            hourly = self._aggregate(start, end, 3600)
            profile = [empty_stats() for _ in range(24)]
            heatmap = {(day, hour): empty_stats() for day in range(7) for hour in range(24)}
            for bucket, stats in hourly.items():
                local_hour = bucket // 3600 + 7
                hour, weekday = local_hour % 24, (local_hour // 24 + 3) % 7
                merge(profile[hour], stats)
                merge(heatmap[weekday, hour], stats)
            describe = lambda stats: {"mean": stats["raw_sum"] / stats["valid"] if stats["valid"] else None,
                                      "max": stats["maximum"], "valid_seconds": stats["valid"]}
            summary = {"mean": total["raw_sum"] / total["valid"] if total["valid"] else None,
                       "min": total["minimum"], "max": total["maximum"],
                       "recorded_seconds": total["n"], "valid_seconds": total["valid"],
                       "expected_seconds": end - start, "unknown_seconds": end - start - total["valid"],
                       "coverage": total["valid"] / (end - start), "occupied_seconds": total["occupied"],
                       "occupied_ratio": total["occupied"] / total["valid"] if total["valid"] else None,
                       "person_minutes": total["raw_sum"] / 60,
                       "mean_inference_ms": total["latency_sum"] / total["latency_n"] if total["latency_n"] else None}
            return {"start": start, "end": end, "step_seconds": step, "points": points,
                    "summary": summary, "meta": self.meta(),
                    "hourly_profile": [{"hour": hour, **describe(stats)} for hour, stats in enumerate(profile)],
                    "heatmap": [{"weekday": day, "hour": hour, **describe(stats)} for (day, hour), stats in heatmap.items()],
                    "distribution": self._distribution(start, end)}

    def rows(self, start: int, end: int, before: int | None = None, limit: int = 50) -> dict:
        self.validate_range(start, end)
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        upper = min(end, before) if before is not None else end
        with self.lock:
            data = self.db.execute(f"SELECT {COLUMNS} FROM observations WHERE ts>=? AND ts<? ORDER BY ts DESC LIMIT ?", (start, upper, limit + 1)).fetchall()
        page = [dict(row) for row in data[:limit]]
        return {"rows": page, "next_before": page[-1]["ts"] if len(data) > limit else None}

    def csv_chunks(self, start: int, end: int) -> Iterable[bytes]:
        self.validate_range(start, end)
        yield b"\xef\xbb\xbf" + b"sampled_at_utc,observed_at,raw_count,median_5s,inference_ms,state,source\r\n"
        after = start - 1
        while True:
            # Keyset pages release the lock before network writes, so a slow
            # export cannot block new camera observations.
            with self.lock:
                rows = self.db.execute(f"SELECT {COLUMNS} FROM observations WHERE ts>? AND ts<? ORDER BY ts LIMIT 2000", (after, end)).fetchall()
            if not rows:
                return
            stream = io.StringIO(newline="")
            writer = csv.writer(stream)
            for row in rows:
                writer.writerow((iso(row["ts"]), *tuple(row)[1:]))
            yield stream.getvalue().encode("utf-8")
            after = rows[-1]["ts"]


class HistoryRecorder:
    """Sample independently of SQLite latency. Never synthesize missed observations."""

    MAX_PENDING = 120

    def __init__(self, store: HistoryStore, status: Callable[[], dict]):
        self.store, self.status = store, status
        self.stop = threading.Event()
        self.ready = threading.Condition()
        self.pending: deque[tuple] = deque()
        self.finished = False
        self.thread = threading.Thread(target=self._run, name="history-sampler", daemon=True)
        self.writer = threading.Thread(target=self._write, name="history-writer", daemon=True)

    def start(self) -> None:
        self.writer.start()
        self.thread.start()

    def close(self) -> None:
        self.stop.set()
        deadline = time.monotonic() + 10
        for worker in (self.thread, self.writer):
            worker.join(timeout=max(0, deadline - time.monotonic()))
            if worker.is_alive():
                raise RuntimeError(f"{worker.name} did not stop")
        if self.pending:
            raise RuntimeError(f"{len(self.pending)} history samples not committed")
        self.store.writer_status = "stopped"

    def _sample(self, ts: int) -> None:
        row = observation(ts, self.status())
        with self.ready:
            if len(self.pending) >= self.MAX_PENDING:
                raise BufferError("History queue full")
            self.pending.append(row)
            self.store.pending_samples = len(self.pending)
            self.ready.notify()

    def _run(self) -> None:
        previous = None
        try:
            while not self.stop.is_set():
                ts = math.floor(time.time())
                if ts != previous:
                    try:
                        self._sample(ts)
                    except Exception as error:
                        self.store.dropped_samples += 1
                        self.store.last_error = type(error).__name__
                        self.store.writer_status = "error"
                        if self.store.dropped_samples % 60 == 1:
                            print(f"History sample dropped: {type(error).__name__}", flush=True)
                    previous = ts
                self.stop.wait(max(0.05, ts + 1.01 - time.time()))
        finally:
            with self.ready:
                self.finished = True
                self.ready.notify()

    def _write(self) -> None:
        last_log = None
        while True:
            with self.ready:
                self.ready.wait_for(lambda: self.pending or self.finished)
                if not self.pending:
                    return
                batch = list(self.pending)
            # Keep entries queued until commit, without holding the sampler lock.
            try:
                self.store.append_many(batch)
            except Exception as error:
                self.store.last_error = type(error).__name__
                self.store.writer_status = "error"
                now = time.monotonic()
                if last_log is None or now - last_log >= 60:
                    print(f"History write failed: {type(error).__name__}", flush=True)
                    last_log = now
                if self.finished:
                    print(f"History shutdown: {len(self.pending)} uncommitted samples", flush=True)
                    return
                self.stop.wait(1)
                continue
            with self.ready:
                for _ in batch:
                    self.pending.popleft()
                self.store.pending_samples = len(self.pending)
                self.store.writer_status = "recording"
