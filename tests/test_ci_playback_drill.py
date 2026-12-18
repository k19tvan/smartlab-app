"""Isolated PR drill for the playback retention label."""
import unittest
from pathlib import Path


class PlaybackHelp(unittest.TestCase):
    def test_hours_match_retention(self):
        page = (Path(__file__).resolve().parents[1] / "frontend" / "index.html").read_text(encoding="utf-8")
        self.assertTrue("trong 24 gi\u1edd" in page, "Unexpected playback retention label")
