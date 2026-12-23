import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from unittest.mock import patch

import cv2
import numpy as np

from app.config import Settings, camera_url
from app.yolo_client import YoloClient, YoloError, YoloTimeout

RESPONSE = {"model": "YOLO26x", "width": 1280, "height": 720, "count": 2, "inference_ms": 150.0,
            "boxes": [{"xyxy": [10, 20, 110, 220], "confidence": 0.9, "class_id": 0},
                      {"xyxy": [0, 0, 5, 5], "confidence": 0.8, "class_id": 2}]}


class FakeYolo(BaseHTTPRequestHandler):
    seen = []
    mode = "ok"

    def log_message(self, *_):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        FakeYolo.seen.append((self.headers.get("Authorization"), self.headers.get("Content-Type"), body[:2]))
        if FakeYolo.mode == "slow":
            time.sleep(1)
        if self.headers.get("Authorization") != "Bearer secret" or FakeYolo.mode == "error":
            self.send_response(401 if FakeYolo.mode == "ok" else 500)
            self.end_headers()
            return
        data = json.dumps(RESPONSE).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class YoloClientTests(unittest.TestCase):
    def setUp(self):
        FakeYolo.seen, FakeYolo.mode = [], "ok"
        self.server = HTTPServer(("127.0.0.1", 0), FakeYolo)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1/detect"
        self.frame = np.zeros((1520, 2688, 3), dtype=np.uint8)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_sends_raw_jpeg_with_bearer_key_and_maps_person_boxes_to_source_size(self):
        result = YoloClient(self.url, "secret", timeout=3, send_width=1280).detect(self.frame)
        self.assertEqual(FakeYolo.seen, [("Bearer secret", "image/jpeg", b"\xff\xd8")])
        self.assertEqual(result.raw_count, 1)
        factor = 2688 / 1280
        self.assertEqual(result.boxes[0].xyxy, (10 * factor, 20 * factor, 110 * factor, 220 * factor))
        self.assertEqual(result.inference_ms, 150.0)

    def test_wrong_key_timeout_and_server_error_raise_without_leaking_the_key(self):
        with self.assertRaises(YoloError) as error:
            YoloClient(self.url, "wrong", timeout=3).detect(self.frame)
        self.assertEqual(str(error.exception), "HTTP 401")
        FakeYolo.mode = "slow"
        started = time.monotonic()
        with self.assertRaises(YoloError):
            YoloClient(self.url, "secret", timeout=0.2).detect(self.frame)
        self.assertLess(time.monotonic() - started, 0.9)
        FakeYolo.mode = "error"
        with self.assertRaises(YoloError) as error:
            YoloClient(self.url, "secret", timeout=3).detect(self.frame)
        self.assertNotIn("secret", str(error.exception))

    def test_explicit_proxy_route_uses_system_opener(self):
        with patch("urllib.request.getproxies", return_value={"http": "http://proxy.invalid"}), \
             patch("urllib.request.proxy_bypass", return_value=False), \
             patch("urllib.request.urlopen") as send:
            response = send.return_value.__enter__.return_value
            response.status, response.length = 200, 0
            response.read.return_value = json.dumps(RESPONSE).encode()
            client = YoloClient(self.url, "secret")
            self.assertEqual(client.detect(self.frame).raw_count, 1)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0].full_url, self.url)

    def test_empty_room_is_a_valid_zero_and_malformed_payload_is_rejected(self):
        client = YoloClient(self.url, "secret")
        self.assertEqual(client.parse({"boxes": []}).raw_count, 0)
        for payload in ({}, {"boxes": [{"xyxy": [1, 2], "confidence": 1}]}, {"boxes": "x"}):
            with self.assertRaises(YoloError):
                client.parse(payload)


    def test_inconsistent_count_and_malformed_boxes_never_become_zero(self):
        client = YoloClient(self.url)
        box = RESPONSE["boxes"][0]
        for count in (3, -1, False, "0", None, 0.0):
            with self.subTest(count=count), self.assertRaises(YoloError):
                client.parse({"count": count, "boxes": []})
        for item in (None, {**box, "class_id": False}, {**box, "confidence": 1.1},
                     {**box, "xyxy": [1, 1, 0, 0]}, {**box, "xyxy": [False, 1, 10, 10]}):
            with self.subTest(box=item), self.assertRaises(YoloError):
                client.parse({"count": 1, "boxes": [item]})


class PersistentYolo(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.received.append((self.client_address, self.path, body))
        if self.path != "/v1/detect?lab=1" or self.headers.get("Authorization") != "Bearer secret":
            self.send_error(401)
            return
        data = json.dumps(RESPONSE).encode()
        self.send_response(200)
        if self.server.truncate:
            self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(data) + int(self.server.truncate)))
        self.end_headers()
        if getattr(self.server, "trickle", False):
            try:
                for byte in data:
                    self.wfile.write(bytes([byte]))
                    time.sleep(0.02)
            except OSError:
                pass  # The deadline closes this connection.
            return
        self.wfile.write(data)


class PersistentYoloTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), PersistentYolo)
        self.server.received = []
        self.server.truncate = False
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.client = YoloClient(f"http://127.0.0.1:{self.server.server_port}/v1/detect?lab=1", "secret")
        self.addCleanup(self.client.close)
        self.frame = np.zeros((480, 640, 3), dtype=np.uint8)
        cv2.rectangle(self.frame, (32, 20), (275, 330), (150, 220, 5), -1)

    def test_reuses_http_connection_without_changing_decoded_pixels(self):
        for _ in range(3):
            self.assertEqual(self.client.detect(self.frame).raw_count, 1)
        self.assertEqual(len({peer for peer, _, _ in self.server.received}), 1)
        _, original = cv2.imencode(".jpg", self.frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        optimized = np.frombuffer(self.server.received[0][2], dtype=np.uint8)
        self.assertLess(optimized.size, original.size)
        np.testing.assert_array_equal(cv2.imdecode(optimized, 1), cv2.imdecode(original, 1))

    def test_trickling_response_hits_total_deadline_then_next_frame_recovers(self):
        client = YoloClient(self.client.url, "secret", timeout=0.35)
        self.addCleanup(client.close)
        client.detect(self.frame)
        self.server.trickle = True
        start = time.monotonic()
        with self.assertRaises(YoloTimeout):
            client.detect(self.frame)
        self.assertLess(time.monotonic() - start, 1.5)
        self.assertEqual(client.timeouts, 1)
        self.assertEqual(len(self.server.received), 2)
        self.server.trickle = False
        self.assertEqual(client.detect(self.frame).raw_count, 1)
        self.assertNotEqual(self.server.received[1][0], self.server.received[2][0])
        self.assertEqual(client.sent_quality, 60)
        self.assertEqual(client.compact_requests, 1)

    def test_congestion_preserves_geometry_and_restores_quality_after_fast_streak(self):
        image = np.random.default_rng(5).integers(0, 256, (720, 1440, 3), dtype=np.uint8)
        def send(seconds):
            with patch.object(self.client, "_post", return_value=RESPONSE), patch(
                    "app.yolo_client.time.monotonic", side_effect=[0, 0.02, 0.02 + seconds]):
                return self.client.detect(image)

        normal = send(1.5)
        original = self.client.request_bytes
        self.assertEqual(self.client.sent_quality, 85)
        self.assertEqual(send(0.8).boxes, normal.boxes)
        self.assertLess(self.client.request_bytes, original)
        self.assertEqual(self.client.encode_ms, 20)
        self.assertEqual(self.client.http_ms, 800)
        send(1.1)  # Reset the streak.
        for _ in range(self.client.recovery_samples):
            send(0.9)
            self.assertEqual(self.client.sent_quality, 60)
        send(0.8)
        self.assertEqual(self.client.sent_quality, 85)
        self.assertEqual(self.client.request_bytes, original)

    def test_incomplete_response_is_not_replayed_or_used_as_a_detection(self):
        self.server.truncate = True
        with self.assertRaises(YoloError):
            self.client.detect(self.frame)
        self.assertEqual(len(self.server.received), 1)
        self.server.truncate = False
        self.assertEqual(self.client.detect(self.frame).raw_count, 1)
        self.assertEqual(len({peer for peer, _, _ in self.server.received}), 2)

    def test_idle_connection_is_replaced_and_close_is_idempotent(self):
        self.client.detect(self.frame)
        self.client._last_response -= 5
        self.client.detect(self.frame)
        self.assertEqual(len({peer for peer, _, _ in self.server.received}), 2)
        self.client.close()
        self.client.close()


class ConfigTests(unittest.TestCase):
    def test_rtsp_url_is_required_and_settings_come_from_env(self):
        with self.assertRaises(ValueError):
            camera_url("http://camera")
        env = {"CAMERA_RTSP_URL": "rtsp://u:p@host/1", "YOLO_API_URL": "http://y/v1/detect",
               "YOLO_API_KEY": "k", "INFERENCE_FPS": "3"}
        with patch.dict("os.environ", env, clear=True):
            settings = Settings.from_env()
        self.assertEqual(settings.port, 7474)
        with patch.dict("os.environ", {**env, "PORT": "18080"}, clear=True):
            self.assertEqual(Settings.from_env().port, 18080)
        self.assertEqual((settings.yolo_key, settings.inference_fps, settings.yolo_timeout), ("k", 3.0, 2.0))
        with patch.dict("os.environ", {**env, "INFERENCE_FPS": "99"}, clear=True):
            with self.assertRaises(ValueError):
                Settings.from_env()


if __name__ == "__main__":
    unittest.main()
