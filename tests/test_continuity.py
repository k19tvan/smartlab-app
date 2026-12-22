"""Exercise the operator check against a real Core HTTP server and temporary SQLite."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

from app.history import HistoryStore, iso
from app.server import ViewerServer
from ops.check_continuity import Web, check, compare, pod_identities


class ContinuityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = HistoryStore(self.root / "history.sqlite3")
        self.addCleanup(self.store.close)
        self.frames = 5
        image = cv2.imencode(".jpg", np.zeros((10, 10, 3), np.uint8))[1].tobytes()
        camera = SimpleNamespace(status=self.live, snapshot=lambda: SimpleNamespace(jpeg=image))
        server = ViewerServer(("127.0.0.1", 0), camera, self.store, self.root)
        threading.Thread(target=server.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.web = Web(f"http://127.0.0.1:{server.server_port}")
        self.end = int(time.time()) - 40

    def live(self):
        self.frames += 1
        return dict(camera_online=True, online=True, inference_state="running",
                    raw_count=0, frame_age_seconds=.2, frames_published=self.frames)

    def clip(self, start, end):
        path = self.root / f"{start * 1000}-{end * 1000}.mp4"
        path.write_bytes(bytes(4) + b"ftyp" + bytes(64))
        return path

    def test_before_after_across_pages_and_lost_clip(self):
        end = self.end
        self.store.append_many((t, iso(t), 0, 0., 10., "ok", "live")
                               for t in range(end - 501, end + 30))
        old = self.clip(end - 501, end)
        with patch("ops.check_continuity.time.time", return_value=end + 1):
            before = check(self.web, 501)
        self.assertEqual(before["valid"], 501)
        self.clip(end, end + 30)
        with patch("ops.check_continuity.time.time", return_value=end + 30):
            result = check(self.web, 60, before)
            self.assertEqual(result["recorded"], 531)
            self.assertEqual(result["video_missing"], 0)
            self.frames = 0
            with self.assertRaisesRegex(ValueError, "counter"):
                check(self.web, 60, before)
            old.unlink()
            with self.assertRaisesRegex(ValueError, "disappeared"):
                check(self.web, 60, before)

    def test_distinguishes_missing_timestamp_offline_and_empty_room(self):
        end = self.end
        self.store.append((end-3, iso(end-3), 0, 0., 10., "ok", "live"))
        self.store.append((end-1, None, None, None, None, "offline", "live"))
        self.clip(end-3, end)
        result = check(self.web, 3)
        self.assertEqual(result["missing"], 1)
        self.assertEqual(result["first_gap"], end-2)
        self.assertEqual(result["unavailable"], 1)
        self.assertEqual(result["valid"], 1)

    def test_csv_and_chart_disagreement(self):
        with self.assertRaisesRegex(ValueError, "CSV"):
            compare({1: 0}, [], {}, 1, 2)
        with self.assertRaisesRegex(ValueError, "Chart"):
            compare({}, [], {"summary": dict(recorded_seconds=1, expected_seconds=1,
                                              valid_seconds=0)}, 1, 2)

    def test_pod_identity_requires_both_ready_containers(self):
        items = [dict(metadata=dict(uid=name, labels=dict(app=name)),
                      status=dict(containerStatuses=[dict(name=name, ready=True, containerID=name,
                                                           restartCount=0, imageID="digest")]))
                 for name in ("core", "recorder")]
        with patch("ops.check_continuity.subprocess.check_output") as get:
            get.return_value = json.dumps(dict(items=items))
            self.assertEqual(pod_identities("smartlab-prod")["core"]["restarts"], 0)
            items[1]["status"]["containerStatuses"][0]["ready"] = False
            get.return_value = json.dumps(dict(items=items))
            with self.assertRaisesRegex(ValueError, "ready recorder"):
                pod_identities("smartlab-prod")
