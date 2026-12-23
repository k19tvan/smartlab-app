import contextlib
import io
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

from app.yolo_client import Detection, PersonBox, YoloError, YoloTimeout
from app.live_camera import LiveCamera, render_preview
from app.server import ViewerServer, metrics_text


def detection(count=1):
    return Detection(tuple(PersonBox((40, 40, 140, 180), 0.9) for _ in range(count)), 95.0)


def camera():
    detector = SimpleNamespace(imgsz=1280, conf=0.35, warmup=Mock(), detect=Mock(return_value=detection()))
    result = LiveCamera("rtsp://private-camera.invalid/stream", detector)
    result.inference_state = "running"
    return result


class LiveCameraTests(unittest.TestCase):
    def test_true_zero_is_valid_and_snapshot_has_count_overlay(self):
        source = camera()
        frame = source.receive(np.zeros((240, 320, 3), dtype=np.uint8))
        self.assertTrue(source.publish(frame, detection(0)))
        status = source.status()
        self.assertTrue(status["online"])
        self.assertEqual(status["raw_count"], 0)
        self.assertEqual(status["smoothed_count"], 0.0)
        preview = cv2.imdecode(np.frombuffer(source.snapshot().jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertGreater(preview.sum(), 0)
        self.assertEqual(frame.image.sum(), 0)

    def test_stale_frame_clears_counts_instead_of_showing_empty_room(self):
        source = camera()
        frame = source.receive(np.zeros((240, 320, 3), dtype=np.uint8))
        source.publish(frame, detection())
        with patch('app.live_camera.time.monotonic', return_value=frame.captured_at + 4):
            self.assertIsNone(source.snapshot())
            status = source.status()
        self.assertFalse(status["online"])
        self.assertIsNone(status["raw_count"])
        self.assertIsNone(status["smoothed_count"])

    def test_reconnect_discards_in_flight_result_from_old_connection(self):
        source = camera()
        old = source.receive(np.zeros((240, 320, 3), dtype=np.uint8))
        source.disconnected()
        current = source.receive(np.zeros((240, 320, 3), dtype=np.uint8))
        self.assertFalse(source.publish(old, detection(3)))
        self.assertTrue(source.publish(current, detection(1)))
        self.assertEqual(source.status()["raw_count"], 1)

    def test_median_samples_once_per_second_despite_faster_inference(self):
        source = camera()
        start = time.monotonic()
        source._started = start
        for offset, count, expected in ((0.1, 1, 1.0), (0.5, 5, 1.0), (1.1, 3, 2.0)):
            with patch('app.live_camera.time.monotonic', return_value=start + offset):
                frame = source.receive(np.zeros((240, 320, 3), dtype=np.uint8))
                source.publish(frame, detection(count))
                self.assertEqual(source.status()["raw_count"], count)
                self.assertEqual(source.status()["smoothed_count"], expected)

    def test_reconnect_resets_median_and_fps(self):
        source = camera()
        image = np.zeros((120, 160, 3), np.uint8)
        source.publish(source.receive(image), detection(3))
        source.disconnected()
        self.assertNotEqual(source.status()["inference_state"], "running")
        source.publish(source.receive(image), detection(0))
        self.assertEqual(source.status()["smoothed_count"], 0)
        self.assertIsNone(source.status()["inference_fps"])

    def test_timeout_with_live_rtsp_keeps_preview_and_drops_late_count(self):
        source = camera()
        image = np.zeros((120, 160, 3), np.uint8)
        source.publish(source.receive(image), detection(3))
        source.receive(image)
        now = source.latest.captured_at

        def slow_result(_):
            clock.return_value = now + 3.5
            raw = source.receive(image)
            source.publish(raw)
            source.stop.set()
            return detection(8)

        source.detector.detect.side_effect = slow_result
        with patch("app.live_camera.time.monotonic", return_value=now) as clock:
            source._infer()
            status = source.status()
            self.assertTrue(status["online"])
            self.assertIsNone(status["raw_count"])
            self.assertEqual(status["inference_state"], "degraded")
            metrics = metrics_text(status)
            self.assertIn(b"smartlab_inference_up 0", metrics)
            self.assertIn(b"smartlab_inference_dropped_total 1", metrics)
            self.assertIn(b"smartlab_yolo_request_ms 3500", metrics)
            clock.return_value += 0.1
            pending = source.receive(image)
            clock.return_value += 0.1
            source.publish(source.receive(image))
            self.assertTrue(source.publish(pending, detection(0)))
            self.assertIsNone(source.status()["inference_fps"])
            self.assertIn(b"smartlab_inference_up 1", metrics_text(source.status()))

    def test_preview_scales_boxes_after_inference_without_modifying_source(self):
        image = np.zeros((1520, 2688, 3), dtype=np.uint8)
        result = Detection((PersonBox((1000, 500, 1400, 1000), 0.9),), 95.0)
        jpeg = render_preview(image, result, 1.0)
        decoded = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(decoded.shape[:2], (724, 1280))
        self.assertGreater(decoded[300:400, 474:479, 1].max(), 180)
        self.assertEqual(image.sum(), 0)

    def test_yolo_failure_degrades_without_stale_counts_then_recovers(self):
        source = camera()
        source.backoff_base = 0.05
        source.inference_state = "loading"
        source.detector.detect.side_effect = [YoloError("HTTP 500"), RuntimeError("secret camera URL must not escape"), detection(2)]
        source.start = lambda: None
        thread = threading.Thread(target=source._infer, daemon=True)
        with contextlib.redirect_stdout(io.StringIO()) as log:
            thread.start()
            deadline = time.monotonic() + 5
            seen = set()
            while "running" not in seen and time.monotonic() < deadline:
                source.receive(np.zeros((240, 320, 3), dtype=np.uint8))
                seen.add(source.inference_state)
                time.sleep(0.02)
            source.stop.set()
            with source.condition:
                source.condition.notify_all()
            thread.join(timeout=3)
        self.assertIn("degraded", seen)
        self.assertEqual(source.inference_state, "running")
        self.assertNotIn("secret", log.getvalue())

    def test_first_timeout_uses_latest_frame_but_repeated_failures_back_off(self):
        source = camera()
        image = np.zeros((120, 160, 3), np.uint8)
        source.publish(source.receive(image), detection(3))
        source.receive(image)
        start = source.latest.captured_at
        seen = []
        waits = []

        def attempt(frame):
            seen.append(int(frame[0, 0, 0]))
            if len(seen) == 3:
                source.stop.set()
                return detection(0)
            clock.return_value += source.request_budget
            source.receive(image + len(seen))
            raise YoloTimeout("TimeoutError")

        def advance(delay):
            waits.append(delay)
            clock.return_value += delay
            if delay:
                source.receive(image + 5)

        source.detector.detect.side_effect = attempt
        with patch('app.live_camera.time.monotonic', return_value=start) as clock, \
                patch.object(source.stop, "wait", side_effect=advance):
            source._infer()
            self.assertEqual(waits, [0, 0, 2])
            self.assertEqual(seen, [0, 1, 5])
            self.assertEqual(source.status()["raw_count"], 0)
            self.assertEqual(source.status()["inference_errors_total"], 2)

    def test_degraded_state_keeps_raw_video_without_counts(self):
        source = camera()
        source.inference_state = "degraded"
        frame = source.receive(np.zeros((240, 320, 3), dtype=np.uint8))
        self.assertTrue(source.publish(frame))
        status = source.status()
        self.assertTrue(status["online"])
        self.assertIsNone(status["raw_count"])

    def test_old_raw_render_cannot_overwrite_inferred_frame(self):
        source = camera()
        frame = source.receive(np.zeros((240, 320, 3), dtype=np.uint8))
        source.publish(frame, detection(2))
        self.assertFalse(source.publish(frame))
        self.assertEqual(source.status()["raw_count"], 2)


class ViewerHTTPTests(unittest.TestCase):
    def setUp(self):
        self.camera = camera()
        frame = self.camera.receive(np.zeros((240, 320, 3), dtype=np.uint8))
        self.camera.publish(frame, detection(2))
        self.temp = tempfile.TemporaryDirectory()
        self.recordings = Path(self.temp.name)
        self.server = ViewerServer(("127.0.0.1", 0), self.camera, recording_root=self.recordings)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.camera.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def test_status_and_snapshot_share_published_inference_without_private_source(self):
        with urllib.request.urlopen(self.base + "/api/status", timeout=2) as response:
            data = response.read()
            self.assertEqual(json.loads(data)["raw_count"], 2)
            self.assertNotIn(b"rtsp", data)
            self.assertNotIn(b"private-camera", data)
        with urllib.request.urlopen(self.base + "/snapshot.jpg", timeout=2) as response:
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.read(), self.camera.snapshot().jpeg)

    def test_two_stream_clients_reuse_the_same_inferred_jpeg(self):
        for _ in range(2):
            with urllib.request.urlopen(self.base + "/stream.mjpg", timeout=2) as response:
                self.assertEqual(response.readline().strip(), b"--frame")
                self.assertEqual(response.readline().strip(), b"Content-Type: image/jpeg")
                length = int(response.readline().split(b":")[1].strip())
                self.assertEqual(response.readline(), b"\r\n")
                self.assertEqual(response.read(length), self.camera.snapshot().jpeg)
        self.assertEqual(self.camera.sequence, 1)
        self.camera.detector.detect.assert_not_called()

    def test_camera_offline_returns_503_and_no_count(self):
        self.camera.disconnected()
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(self.base + "/snapshot.jpg", timeout=2)
        self.assertEqual(error.exception.code, 503)
        error.exception.close()
        with urllib.request.urlopen(self.base + "/api/status", timeout=2) as response:
            self.assertIsNone(json.load(response)["raw_count"])

    def test_probes_metrics_and_unknown_paths(self):
        with urllib.request.urlopen(self.base + "/livez", timeout=2) as response:
            self.assertEqual(response.status, 200)
        with urllib.request.urlopen(self.base + "/metrics", timeout=2) as response:
            text = response.read().decode()
            self.assertIn("smartlab_people_count 2", text)
            self.assertIn("smartlab_inference_up 1", text)
            self.assertIn("smartlab_last_clip_age_seconds NaN", text)
        for path in ("/", "/server.py"):
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(self.base + path, timeout=2)
            self.assertEqual(error.exception.code, 404)
            error.exception.close()

    def test_playback_and_metrics_include_two_day_old_clip_but_exclude_three_days(self):
        now = time.time_ns() // 1000000
        for days, code in [(2, 200), (3, 404)]:
            end = now - days * 86400000
            name = f"{end-30000}-{end}.mp4"
            (self.recordings / name).write_bytes(b"video")
            url = self.base + "/recordings/" + name
            if code == 200:
                with urllib.request.urlopen(url, timeout=2) as response:
                    self.assertEqual(response.read(), b"video")
            else:
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(url, timeout=2)
                self.assertEqual(error.exception.code, code)
                error.exception.close()
        with urllib.request.urlopen(self.base + "/metrics", timeout=2) as response:
            gauges = dict(line.split() for line in response.read().decode().splitlines())
        self.assertEqual(gauges["smartlab_recording_clips"], "1")
        self.assertAlmostEqual(float(gauges["smartlab_last_clip_age_seconds"]), 2 * 86400, delta=5)

    def test_recordings_are_listed_and_support_range_requests(self):
        now = time.time_ns() // 1000000
        name = f"{now - 30000}-{now}.mp4"
        (self.recordings / name).write_bytes(bytes(range(100)))
        (self.recordings / "part-00000001.mp4").write_bytes(b"partial")
        with urllib.request.urlopen(self.base + "/api/recordings", timeout=2) as response:
            self.assertEqual(json.load(response), [[now - 30000, now]])
        request = urllib.request.Request(self.base + "/recordings/" + name, headers={"Range": "bytes=10-19"})
        with urllib.request.urlopen(request, timeout=2) as response:
            self.assertEqual(response.status, 206)
            self.assertEqual(response.headers["Content-Range"], "bytes 10-19/100")
            self.assertEqual(response.read(), bytes(range(10, 20)))
        request = urllib.request.Request(self.base + "/recordings/" + name, headers={"Range": "bytes=500-"})
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request, timeout=2)
        self.assertEqual(error.exception.code, 416)
        error.exception.close()
        with self.assertRaises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(self.base + "/recordings/part-00000001.mp4", timeout=2)
        self.assertEqual(error.exception.code, 404)
        error.exception.close()


if __name__ == "__main__":
    unittest.main()
