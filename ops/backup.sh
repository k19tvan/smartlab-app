#!/usr/bin/env bash
# Consistent SQLite snapshot using the Online Backup API, verified before it is reported.
# Usage: ops/backup.sh [output-dir]   (reads DATABASE_PATH, default /data/history/history.sqlite3)
set -euo pipefail
umask 077

db="${DATABASE_PATH:-/data/history/history.sqlite3}"
out="${1:-/tmp/smartlab-backup}"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
snapshot="$out/history-$stamp.sqlite3"

mkdir -p "$out"
python3 - "$db" "$snapshot" <<'PY'
import sqlite3, sys
from pathlib import Path
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
Path(sys.argv[2]).touch(exist_ok=False)
dst = sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
result = dst.execute("PRAGMA integrity_check").fetchone()[0]
version = dst.execute("PRAGMA user_version").fetchone()[0]
if result != "ok":
    raise SystemExit(f"integrity_check failed: {result}")
print(f"schema_version={version}")
PY
(cd "$out" && sha256sum -- "${snapshot##*/}") | tee "$snapshot.sha256"
echo "backup ok: $snapshot"
