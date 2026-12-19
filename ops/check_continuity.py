"""Compare stable API endpoints before and after a rollout, using read-only calls."""
import argparse
import json
import subprocess
from pathlib import Path
from urllib.request import Request, urlopen


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def identity(service, namespace):
    if namespace:
        result = subprocess.check_output(["kubectl", "-n", namespace, "get", "pods",
                                          "-l", f"app={service}", "-o", "json"])
        pods = json.loads(result)["items"]
        require(len(pods) == 1, f"Expected one {service} pod")
        pod = pods[0]
        containers = pod["status"].get("containerStatuses", [])
        require(not pod["metadata"].get("deletionTimestamp") and containers and all(c["ready"] for c in containers),
                f"{service} is terminating or unready")
        return [pod["metadata"]["uid"], sum(c["restartCount"] for c in containers)]
    ids = subprocess.check_output(["docker", "compose", "ps", "-q", service], text=True).split()
    require(len(ids) == 1, f"Expected one running {service} container")
    return subprocess.check_output(["docker", "inspect", "-f", "{{.Id}} {{.State.StartedAt}}", ids[0]],
                                   text=True).split()


def read(base, path):
    with urlopen(base + path, timeout=6) as response:
        return json.load(response)


def check_clip(base, clip):
    request = Request(f"{base}/recordings/{clip[0]}-{clip[1]}.mp4", headers={"Range": "bytes=0-31"})
    with urlopen(request, timeout=6) as response:
        require(response.status == 206 and response.read(32)[4:8] == b"ftyp", "Clip range unavailable")


def capture(base, namespace, recorder, expected):
    with urlopen(base + "/api/status", timeout=6) as response:
        release = response.headers.get("X-Release")
        status = json.load(response)
    require(release == expected, f"Expected X-Release {expected}, received {release}")
    require(status["online"] and status["camera_online"], "No fresh preview")
    meta = read(base, "/api/history/meta")
    require(not meta["write_error"] and meta["sample_count"] > 0, "History unavailable")
    state = dict(release=release, namespace=namespace, core=identity("core", namespace),
                 ts=meta["last_ts"], frames=status["frames_published"], samples=meta["sample_count"],
                 inference=status["inference_state"])
    if recorder:
        clips = read(base, "/api/recordings")
        require(clips, "Wait for a complete recording")
        check_clip(base, clips[-1])
        state.update(recorder=identity("recorder", namespace), clip=clips[-1])
    return state


def compare(base, old, new):
    for key in ("namespace", "core", "recorder"):
        require(new.get(key) == old.get(key), f"{key} changed during API rollout")
    require(new["release"] != old["release"], "API release did not change")
    require(new["frames"] > old["frames"], "Camera frame counter did not advance")
    require(new["ts"] > old["ts"] and new["samples"] > old["samples"], "History did not advance")
    start, end = old["ts"], new["ts"] + 1
    summary = read(base, f"/api/history?start={start}&end={end}")["summary"]
    missing = end - start - summary["recorded_seconds"]
    require(missing == 0, f"Missing history seconds: {missing}")
    if "clip" in old:
        require(new["clip"][1] > old["clip"][1], "Wait for a newer clip")
        check_clip(base, old["clip"])
    print("Continuity OK, missing history seconds: 0")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["before", "after"])
    parser.add_argument("baseline", type=Path)
    parser.add_argument("--release", required=True)
    parser.add_argument("--base", default="http://127.0.0.1:8080")
    parser.add_argument("--namespace", help="Kubernetes namespace (default: local Compose)")
    parser.add_argument("--with-recorder", action="store_true")
    args = parser.parse_args()
    base = args.base.rstrip("/")
    state = capture(base, args.namespace, args.with_recorder, args.release)
    print(json.dumps(state))
    if args.mode == "before":
        with args.baseline.open("x") as output:
            json.dump(state, output)
    else:
        compare(base, json.loads(args.baseline.read_text()), state)
