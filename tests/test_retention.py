import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app import recordings
from recorder import recorder


class RetentionTests(unittest.TestCase):
    def test_one_failed_delete_does_not_block_other_expired_clips(self):
        now = 1800000000000
        cutoff = now - recorder.RETENTION_MS
        blocked, expired, fresh = (Mock(spec=Path) for _ in range(3))
        for path, end in zip((blocked, expired, fresh), (cutoff - 1, cutoff, cutoff + 1)):
            path.name = f"{end - 30000}-{end}.mp4"
        blocked.unlink.side_effect = [PermissionError("private path"), None]
        root = Mock(spec=Path)
        root.glob.side_effect = [[blocked, expired, fresh], [blocked, fresh]]

        with patch("builtins.print") as log:
            recorder.prune(root, now)
            expired.unlink.assert_called_once_with(missing_ok=True)
            fresh.unlink.assert_not_called()
            log.assert_called_once()
            self.assertIn("PermissionError", str(log.call_args))
            self.assertNotIn("private path", str(log.call_args))
            self.assertNotIn(blocked.name, str(log.call_args))
            recorder.prune(root, now)
            self.assertEqual(blocked.unlink.call_count, 2)
            fresh.unlink.assert_not_called()
            log.assert_called_once()

    def test_72_hour_cutoff_uses_clip_end_for_listing_and_cleanup(self):
        now = 1800000000000
        cutoff = now - 72 * 3600000
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ends = (cutoff - 1, cutoff, cutoff + 1, now - 2 * 86400000, now)
            for end in ends:
                (root / f"{end - 30000}-{end}.mp4").touch()
            partial = root / "part-00000001.mp4"
            partial.touch()
            expected = [(end - 30000, end) for end in ends[2:]]
            self.assertEqual(recordings.clips(root, now), expected)
            recorder.prune(root, now)
            self.assertEqual({p.name for p in root.iterdir()},
                             {partial.name} | {f"{a}-{b}.mp4" for a, b in expected})
