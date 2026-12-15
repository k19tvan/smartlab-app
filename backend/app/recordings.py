"""Read side of the clip archive. The recorder service is the only writer."""
import re
from pathlib import Path

RETENTION_MS = 7 * 24 * 3600 * 1000
NAME = re.compile(r"(\d{13})-(\d{13})\.mp4")


def clips(root: Path, now_ms: int) -> list[tuple[int, int]]:
    cutoff = now_ms - RETENTION_MS
    result = []
    for path in Path(root).glob("*.mp4"):
        match = NAME.fullmatch(path.name)
        if match:
            start, end = map(int, match.groups())
            if end > cutoff and start < end:
                result.append((start, end))
    return sorted(result)
