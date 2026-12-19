"""Create a consistent SQLite snapshot and prepare an immutable S3 object key."""
import base64
import hashlib
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


def snapshot(source, work):
    start = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = work / "history.sqlite3"
    target.unlink(missing_ok=True)
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(target)) as dst:
            src.backup(dst, pages=256, sleep=0.2)
            if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite integrity check failed")
            schema = dst.execute("PRAGMA user_version").fetchone()[0]
            if schema != 1:
                raise ValueError("Unexpected history schema")
            (work / "schema").write_text(str(schema))
            count, latest = dst.execute("SELECT count(*),max(ts) FROM observations").fetchone()
            if not count or latest is None:
                raise ValueError("No observations")
    with target.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").digest()
    key = f"sqlite/history-{start}-{uuid.uuid4().hex}.sqlite3"
    (work / "key").write_text(key)
    (work / "checksum").write_text(base64.b64encode(digest).decode())
    print(key, "sha256", digest.hex(), "rows", count, "latest", latest)


if __name__ == "__main__":
    snapshot(Path("/data/history/history.sqlite3"), Path("/work"))
