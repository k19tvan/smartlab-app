import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from backup.snapshot import snapshot


class BackupImageTest(unittest.TestCase):
    def test_snapshot_with_wal_and_schema(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            source = work / "live.db"
            db = sqlite3.connect(source)
            try:
                db.executescript("PRAGMA journal_mode=WAL; PRAGMA user_version=1; "
                                 "CREATE TABLE observations(ts INTEGER); INSERT INTO observations VALUES(100);")
                snapshot(source, work)
                self.assertEqual((work / "schema").read_text(), "1")
                import base64
                expected = hashlib.sha256((work / "history.sqlite3").read_bytes()).digest()
                self.assertEqual((work / "checksum").read_text(), base64.b64encode(expected).decode())
                db.execute("PRAGMA user_version=2")
                with self.assertRaises(ValueError):
                    snapshot(source, work)
            finally:
                db.close()
