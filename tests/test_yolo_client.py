import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np

from app.config import Settings, camera_url
from app.yolo_client import YoloClient, YoloError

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


class ConfigTests(unittest.TestCase):
    def test_rtsp_url_is_required_and_settings_come_from_env(self):
        with self.assertRaises(ValueError):
            camera_url("http://camera")
        env = {"CAMERA_RTSP_URL": "rtsp://u:p@host/1", "YOLO_API_URL": "http://y/v1/detect",
               "YOLO_API_KEY": "k", "INFERENCE_FPS": "3"}
        from unittest.mock import patch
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
