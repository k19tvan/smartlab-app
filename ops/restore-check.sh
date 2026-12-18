#!/usr/bin/env bash
# Verify a snapshot into an isolated copy; never touches the live database.
# Usage: ops/restore-check.sh <snapshot.sqlite3>
set -euo pipefail

snapshot="${1:?usage: restore-check.sh <snapshot.sqlite3>}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

cp -- "$snapshot" "$work/restore.sqlite3"
python3 - "$work/restore.sqlite3" "$snapshot" <<'PY'
import hashlib
import re
import sqlite3
import sys
from pathlib import Path

copy, original = map(Path, sys.argv[1:])
# Old manifests may include the source directory. Never open the path in a manifest.
lines = Path(str(original) + ".sha256").read_text().splitlines()
if len(lines) != 1:
    raise SystemExit("Expected one SHA-256 entry")
# GNU sha256sum uses either a space (text) or '*' (binary) after its separator.
entry = re.fullmatch(r"([0-9a-f]{64}) [ *](.+)", lines[0])
if not entry or Path(entry[2]).name != original.name:
    raise SystemExit("Snapshot name mismatch")
expected = entry[1]
digest = hashlib.sha256()
with copy.open("rb") as source:
    for block in iter(lambda: source.read(1024 * 1024), b""):
        digest.update(block)
if digest.hexdigest() != expected:
    raise SystemExit("Snapshot SHA-256 mismatch")
db = sqlite3.connect(f"{copy.as_uri()}?mode=ro", uri=True)
check = db.execute("PRAGMA integrity_check").fetchone()[0]
rows, first, last = db.execute("SELECT COUNT(*), MIN(ts), MAX(ts) FROM observations").fetchone()
print(f"integrity_check={check} rows={rows} first_ts={first} last_ts={last}")
raise SystemExit(0 if check == "ok" else 1)
PY
