import json
import unittest
from unittest.mock import patch

from ops.check_continuity import compare, identity


class ContinuityTests(unittest.TestCase):
    def test_kubernetes_identity_includes_container_restarts(self):
        pod = {"metadata": {"uid": "pod-1"}, "status": {"containerStatuses": [{"ready": True, "restartCount": 3}]}}
        with patch("subprocess.check_output", return_value=json.dumps({"items": [pod]})) as call:
            self.assertEqual(identity("core", "smartlab-smoke"), ["pod-1", 3])
            self.assertIn("app=core", call.call_args.args[0])
        with patch("subprocess.check_output", return_value=json.dumps({"items": [pod, pod]})):
            with self.assertRaises(SystemExit):
                identity("core", "smartlab-smoke")

    @patch("ops.check_continuity.read")
    def test_gaps_restarts_and_frozen_frames_fail(self, read):
        old = dict(core=["pod-1", 0], ts=100, frames=10, samples=5, release="v1")
        new = dict(old, ts=102, frames=12, samples=7, release="v2")
        read.return_value = {"summary": {"recorded_seconds": 3}}
        compare("http://web", old, new)
        for change in (dict(core=["pod-1", 1]), dict(core=["pod-2", 0]), dict(frames=10), dict(release="v1")):
            with self.assertRaises(SystemExit):
                compare("http://web", old, {**new, **change})
        read.return_value = {"summary": {"recorded_seconds": 2}}
        with self.assertRaisesRegex(SystemExit, "Missing history seconds: 1"):
            compare("http://web", old, new)
