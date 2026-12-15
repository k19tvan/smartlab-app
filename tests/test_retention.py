import tempfile
import unittest
from pathlib import Path

from app import recordings
from recorder import recorder


class RetentionTests(unittest.TestCase):
    def test_seven_day_cutoff_uses_clip_end_for_listing_and_cleanup(self):
        now = 1800000000000
        cutoff = now - 7 * 86400000
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ends = (cutoff - 1, cutoff, cutoff + 1, now - 4 * 86400000, now)
            for end in ends:
                (root / f"{end - 30000}-{end}.mp4").touch()
            partial = root / "part-00000001.mp4"
            partial.touch()
            expected = [(end - 30000, end) for end in ends[2:]]
            self.assertEqual(recordings.clips(root, now), expected)
            recorder.prune(root, now)
            self.assertEqual({p.name for p in root.iterdir()},
                             {partial.name} | {f"{a}-{b}.mp4" for a, b in expected})
