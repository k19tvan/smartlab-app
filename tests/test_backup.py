import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from app.history import HistoryStore


class BackupTests(unittest.TestCase):
    def test_restore_verifies_the_downloaded_database_even_when_original_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "history.sqlite3"
            store = HistoryStore(db)
            store.append((1700000000, None, 4, 4, 30.0, "ok", "live"))
            store.close()
            backup = root / "backup"
            subprocess.run(["bash", "ops/backup.sh", str(backup)], env=dict(os.environ, DATABASE_PATH=str(db)),
                           check=True, capture_output=True)
            download = shutil.copytree(backup, root / "download")
            copy = next(download.glob("*.sqlite3"))
            checksum = Path(str(copy) + ".sha256")

            def verify(expected):
                result = subprocess.run(["bash", "ops/restore-check.sh", str(copy)], text=True, capture_output=True)
                self.assertEqual(result.returncode == 0, expected, result.stdout + result.stderr)
                if expected:
                    self.assertIn("rows=1", result.stdout)
                    self.assertIn("last_ts=1700000000", result.stdout)

            verify(True)
            with sqlite3.connect(copy) as altered:
                altered.execute("UPDATE observations SET raw_count=99")
            altered.close()
            verify(False)
            shutil.copyfile(backup / copy.name, copy)
            shutil.rmtree(backup)
            verify(True)
            line = checksum.read_text()
            for marker in ("  ", " *"):
                checksum.write_text(line[:64] + marker + copy.name + "\n")
                verify(True)
            for invalid in (line * 2, line.replace(copy.name, "wrong.sqlite3"),
                            line[:64] + " ?" + copy.name + "\n", ""):
                checksum.write_text(invalid)
                verify(False)
            checksum.unlink()
            verify(False)
