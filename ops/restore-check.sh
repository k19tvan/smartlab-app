#!/usr/bin/env bash
# Verify a snapshot into an isolated copy; never touches the live database.
# Usage: ops/restore-check.sh <snapshot.sqlite3>
set -euo pipefail

snapshot="${1:?usage: restore-check.sh <snapshot.sqlite3>}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

if [ -f "$snapshot.sha256" ]; then
  (cd "$(dirname "$snapshot")" && sha256sum -c "$(basename "$snapshot").sha256")
fi
cp "$snapshot" "$work/restore.sqlite3"
python3 - "$work/restore.sqlite3" <<'PY'
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
check = db.execute("PRAGMA integrity_check").fetchone()[0]
rows, first, last = db.execute("SELECT COUNT(*), MIN(ts), MAX(ts) FROM observations").fetchone()
print(f"integrity_check={check} rows={rows} first_ts={first} last_ts={last}")
raise SystemExit(0 if check == "ok" else 1)
PY
