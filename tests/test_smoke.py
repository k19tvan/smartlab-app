import json
import subprocess
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np


class Web(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path == "/api/status":
            self.server.status["frames_published"] += self.server.step
            self.server.routes[self.path] = json.dumps(self.server.status).encode()
        data = self.server.routes.get(self.path)
        if data is None:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg" if self.path == "/snapshot.jpg" else "application/json")
        self.end_headers()
        self.wfile.write(data)


class SmokeTests(unittest.TestCase):
    def setUp(self):
        self.web = ThreadingHTTPServer(("127.0.0.1", 0), Web)
        self.web.routes = {"/": b"web", "/healthz": b"ok", "/api/recordings": b"[]",
                           "/snapshot.jpg": cv2.imencode(".jpg", np.zeros((32, 32, 3), np.uint8))[1].tobytes()}
        self.web.status = dict(camera_online=True, online=True, inference_state="running", raw_count=0,
                               frame_age_seconds=0.1, frames_published=5)
        self.web.step = 1
        threading.Thread(target=self.web.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)

    def check_smoke(self, expected, *args):
        result = subprocess.run(["bash", "ops/smoke.sh", f"http://127.0.0.1:{self.web.server_port}", *args],
                                capture_output=True, text=True, timeout=12)
        self.assertEqual(result.returncode == 0, expected, result.stdout + result.stderr)

    def test_zero_is_valid_but_missing_or_stale_output_fails(self):
        self.check_smoke(True)
        for key, value in (("raw_count", None), ("raw_count", False), ("online", False),
                           ("frame_age_seconds", 3), ("inference_state", "degraded")):
            with self.subTest(key=key, value=value):
                old = self.web.status[key]
                self.web.status[key] = value
                self.check_smoke(False)
                self.web.status[key] = old

    def test_frozen_frames_fail(self):
        self.web.step = 0
        self.check_smoke(False)

    def test_http_and_jpeg_errors_fail(self):
        del self.web.routes["/healthz"]
        self.check_smoke(False)
        self.web.routes["/healthz"] = b"ok"
        self.web.routes["/snapshot.jpg"] = b"not a jpeg"
        self.check_smoke(False)

    def test_recorder_is_optional_for_smoke_cluster(self):
        self.check_smoke(False, "--require-recordings")
        self.web.routes["/api/recordings"] = b"[[1000,2000]]"
        self.check_smoke(True, "--require-recordings")
