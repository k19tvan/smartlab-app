import os
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from api.main import create_app

EMPTY = dict(online=True, camera_online=True, inference_state="running", raw_count=0,
             smoothed_count=0.0, frame_age_seconds=0.2, frames_published=17,
             history={"write_error": False}, yolo_request_ms=110)


class StatusTests(unittest.TestCase):
    def client(self, version="v1", force="0", env="staging", release="test-sha"):
        with patch.dict(os.environ, CORE_URL="http://core:7474", APP_ENV=env,
                        API_VERSION=version, RELEASE=release, STAGING_FORCE_500=force):
            stack = ExitStack()
            self.addCleanup(stack.close)
            return stack.enter_context(TestClient(create_app()))

    def upstream(self, client, body):
        result = httpx.Response(200, json=body, request=httpx.Request("GET", "http://core:7474/api/status"))
        return patch.object(client.app.state.core, "get", return_value=result)

    def test_v1_preserves_status_v2_adds_quality_and_zero_is_valid(self):
        for version in ("v1", "v2"):
            client = self.client(version)
            with self.upstream(client, EMPTY) as core:
                response = client.get("/api/status?force=1")
                core.assert_awaited_once_with("/api/status")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["X-Release"], "test-sha")
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(response.json(), EMPTY if version == "v1" else dict(EMPTY, data_quality="valid"))
                self.assertEqual(client.get("/readyz").status_code, 200)
                self.assertEqual(client.get("/api/history").status_code, 404)
                metrics = client.get("/metrics").text
                self.assertIn('le="0.3"', metrics)
                self.assertIn('smartlab_http_requests_total{app="smartlab-api",code="200",route="/api/status"} 1.0', metrics)

    def test_invalid_samples_mask_old_counts_but_api_stays_ready(self):
        for version in ("v1", "v2"):
            client = self.client(version, release="")
            for changes in (dict(camera_online=False), dict(online=False), dict(frame_age_seconds=3),
                            dict(frame_age_seconds=None), dict(raw_count=None),
                            *(dict(inference_state=s) for s in ("loading", "disabled", "error", "degraded"))):
                with self.subTest(version=version, changes=changes), self.upstream(client, {**EMPTY, **changes}):
                    response = client.get("/api/status")
                    self.assertEqual(response.headers["X-Release"], version)
                    data = response.json()
                    self.assertIsNone(data["raw_count"])
                    self.assertIsNone(data["smoothed_count"])
                    if version == "v2":
                        self.assertEqual(data["data_quality"], "offline" if "camera_online" in changes else "unavailable")
                    self.assertEqual(client.get("/readyz").status_code, 200)

    def test_failure_codes_and_no_error_leak(self):
        client = self.client()
        for error, code in [(httpx.ReadTimeout("private"), 504), (httpx.ConnectError("private"), 503),
                            (ValueError("private"), 503)]:
            with patch.object(client.app.state.core, "get", side_effect=error):
                response = client.get("/api/status")
                self.assertEqual(response.status_code, code)
                self.assertNotIn("private", response.text)
                self.assertEqual(response.headers["X-Release"], "test-sha")
                self.assertEqual(client.get("/readyz").status_code, 503)
                self.assertEqual(client.get("/livez").status_code, 200)
        for body in ([], {}, dict(EMPTY, raw_count=True), dict(EMPTY, raw_count=-1)):
            with self.upstream(client, body):
                self.assertEqual(client.get("/api/status").status_code, 503)

    def test_fault_is_staging_only_and_does_not_break_health_or_metrics(self):
        for version, env in (("v1", "staging"), ("v2", "production"), ("v2", "")):
            with self.assertRaises(ValueError):
                self.client(version, "1", env)
        with self.assertRaises(ValueError):
            self.client("v2", release="bad\nheader")
        client = self.client("v2", "1")
        with self.upstream(client, EMPTY) as core:
            response = client.get("/api/status")
            core.assert_not_called()
            self.assertEqual(response.status_code, 500)
            self.assertEqual(response.headers["X-Release"], "test-sha")
            self.assertIn('code="500"', client.get("/metrics").text)
            self.assertEqual(client.get("/readyz").status_code, 200)
