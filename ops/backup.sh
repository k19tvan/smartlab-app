#!/usr/bin/env bash
# Consistent SQLite snapshot using the Online Backup API, verified before it is reported.
# Usage: ops/backup.sh [output-dir]   (reads DATABASE_PATH, default /data/history/history.sqlite3)
set -euo pipefail

db="${DATABASE_PATH:-/data/history/history.sqlite3}"
out="${1:-/tmp/smartlab-backup}"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
snapshot="$out/history-$stamp.sqlite3"

mkdir -p "$out"
python3 - "$db" "$snapshot" <<'PY'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
result = dst.execute("PRAGMA integrity_check").fetchone()[0]
version = dst.execute("PRAGMA user_version").fetchone()[0]
if result != "ok":
    raise SystemExit(f"integrity_check failed: {result}")
print(f"schema_version={version}")
PY
sha256sum "$snapshot" | tee "$snapshot.sha256"
echo "backup ok: $snapshot"
