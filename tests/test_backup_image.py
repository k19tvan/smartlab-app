import hashlib
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from backup.snapshot import main, snapshot


class BackupImageTest(unittest.TestCase):
    def test_default_database_path(self):
        with patch.dict(os.environ, clear=True), patch("backup.snapshot.snapshot") as run:
            main()
            run.assert_called_once_with(Path("/data/history/history.sqlite3"), Path("/work"))

    def test_invalid_source_preserves_previous_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            target = work / "history.sqlite3"
            target.write_bytes(b"previous")
            for path in ("", "live.db", str(work), str(work / "missing.db")):
                with self.subTest(path=path), patch.dict(os.environ, DATABASE_PATH=path):
                    with self.assertRaisesRegex(ValueError, "DATABASE_PATH"):
                        main(work)
                    self.assertEqual(target.read_bytes(), b"previous")
            self.assertFalse((work / "missing.db").exists())

    def test_rejects_source_aliases_before_writing(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder) / "work"
            work.mkdir()
            source = Path(folder) / "live.db"
            source.write_bytes(b"live")
            target = work / "history.sqlite3"
            target.write_bytes(b"previous")
            with self.assertRaisesRegex(ValueError, "conflicts"):
                snapshot(work / ".." / "work" / target.name, work)
            self.assertEqual(target.read_bytes(), b"previous")
            for name in ("schema", "key", "checksum", "history.sqlite3-wal",
                         "history.sqlite3-shm", "history.sqlite3-journal", target.name):
                with self.subTest(name=name):
                    output = work / name
                    output.unlink(missing_ok=True)
                    output.hardlink_to(source)
                    with self.assertRaisesRegex(ValueError, "conflicts"):
                        snapshot(source, work)
                    self.assertTrue(output.samefile(source))
                    self.assertEqual(source.read_bytes(), b"live")
                    if output != target:
                        self.assertEqual(target.read_bytes(), b"previous")
                    output.unlink()

    def test_snapshot_with_wal_and_schema(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            source = work / "live #1.db"
            db = sqlite3.connect(source)
            try:
                db.executescript("PRAGMA journal_mode=WAL; PRAGMA user_version=1; "
                                 "CREATE TABLE observations(ts INTEGER); INSERT INTO observations VALUES(100);")
                with patch.dict(os.environ, DATABASE_PATH=str(source)):
                    main(work)
                self.assertEqual((work / "schema").read_text(), "1")
                import base64
                expected = hashlib.sha256((work / "history.sqlite3").read_bytes()).digest()
                self.assertEqual((work / "checksum").read_text(), base64.b64encode(expected).decode())
                db.execute("PRAGMA user_version=2")
                with self.assertRaises(ValueError):
                    snapshot(source, work)
            finally:
                db.close()
