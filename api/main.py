"""Read-only rollout boundary. Only core owns the camera and SQLite writer."""
import os
import time
from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST
from pydantic import BaseModel, Field, StrictBool, StrictInt


class Status(BaseModel):
    online: StrictBool
    camera_online: StrictBool
    inference_state: Literal["loading", "running", "disabled", "degraded", "error"]
    raw_count: StrictInt | None = Field(ge=0)
    frame_age_seconds: float | None = Field(default=None, ge=0, strict=True, allow_inf_nan=False)

    def quality(self):
        if not self.camera_online:
            return "offline"
        if (self.online and self.inference_state == "running" and self.raw_count is not None
                and self.frame_age_seconds is not None and self.frame_age_seconds < 3):
            return "valid"
        return "unavailable"


def create_app():
    version = os.getenv("API_VERSION", "v1")
    release = os.getenv("RELEASE") or version
    force = os.getenv("STAGING_FORCE_500", "0")
    if version not in ("v1", "v2") or force not in ("0", "1"):
        raise ValueError("Invalid API_VERSION or STAGING_FORCE_500")
    if force == "1" and (os.getenv("APP_ENV") != "staging" or version != "v2"):
        raise ValueError("Fault injection requires staging and v2")
    if not release.isascii() or not release.isprintable() or not release.strip() or release != release.strip():
        raise ValueError("Invalid RELEASE")

    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(base_url=os.environ["CORE_URL"], timeout=2, trust_env=False) as client:
            app.state.core = client
            yield

    app = FastAPI(lifespan=lifespan, openapi_url=None)
    registry = CollectorRegistry()
    labels = ("app", "route", "code")
    requests = Counter("smartlab_http_requests", "Status requests", labels, registry=registry)
    duration = Histogram("smartlab_http_request_duration_seconds", "Status latency", labels,
                         buckets=(.01, .025, .05, .1, .2, .3, .5, 1, 2, 5), registry=registry)

    async def read_core():
        try:
            result = await app.state.core.get("/api/status")
            result.raise_for_status()
            body = result.json()
            quality = Status.model_validate(body).quality()
            if quality != "valid":
                body.update(raw_count=None, smoothed_count=None)
            body.pop("data_quality", None)
            if version == "v2":
                body["data_quality"] = quality
            return JSONResponse(body)
        except httpx.TimeoutException:
            return JSONResponse({"error": "core timeout"}, 504)
        except (httpx.HTTPError, ValueError):
            return JSONResponse({"error": "core unavailable"}, 503)

    @app.get("/api/status")
    async def status():
        start = time.monotonic()
        response = JSONResponse({"error": "staging fault"}, 500) if force == "1" else await read_core()
        response.headers.update({"X-Release": release, "Cache-Control": "no-store"})
        key = ("smartlab-api", "/api/status", str(response.status_code))
        requests.labels(*key).inc()
        duration.labels(*key).observe(time.monotonic() - start)
        return response

    @app.get("/livez")
    async def live():
        return {"alive": True}

    @app.get("/readyz")
    async def ready():
        ok = (await read_core()).status_code == 200
        return JSONResponse({"ready": ok}, 200 if ok else 503)

    @app.get("/metrics")
    async def metrics():
        return Response(generate_latest(registry), headers={"Content-Type": CONTENT_TYPE_LATEST})

    return app


app = create_app()
