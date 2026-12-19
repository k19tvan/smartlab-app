"""Update only the image declarations owned by the SmartLab release workflow."""

import re
import subprocess
import sys
from pathlib import Path

REGISTRY = "735750518195.dkr.ecr.ap-southeast-2.amazonaws.com"
SERVICES = {"web", "core", "recorder", "backup"}


def plan_images(repo: Path, release_file: Path) -> dict[Path, str]:
    edits: dict[Path, str] = {}
    for row in release_file.read_text(encoding="utf-8").splitlines():
        service, image = row.split("\t")
        if service not in SERVICES:
            raise ValueError(f"Unsupported service: {service}")
        prefix = f"{REGISTRY}/smartlab-{service}"
        if not re.fullmatch(rf"{re.escape(prefix)}@sha256:[a-f0-9]{{64}}", image):
            raise ValueError(f"Invalid image digest for {service}")
        path = repo / "charts" / f"smartlab-{service}" / "values-staging.yaml"
        if path in edits:
            raise ValueError(f"Duplicate image for {service}")
        contents = path.read_text(encoding="utf-8")
        if len(re.findall(r"^image:", contents, flags=re.MULTILINE)) != 1:
            raise ValueError(f"Ambiguous {service} image")
        pattern = rf"^(image:[ \t]+){re.escape(prefix)}(?::[^\s]+|@sha256:[a-f0-9]{{64}})[ \t]*$"
        if service in ("recorder", "backup") and 'image: ""' in contents.splitlines():
            pattern = r'^(image: )""$'
        updated, count = re.subn(pattern, lambda match: match[1] + image, contents, flags=re.MULTILINE)
        if count != 1:
            raise ValueError(f"Expected exactly one image declaration in {path.name}")
        edits[path] = updated

    if not edits:
        raise ValueError("No images to promote")
    return edits


def update_images(repo: Path, release_file: Path) -> None:
    for path, contents in plan_images(repo, release_file).items():
        path.write_text(contents, encoding="utf-8")


def propose(repo: Path, release_file: Path, sha: str) -> None:
    """Run only in the publisher's fresh clone. Each commit has the same base."""
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Invalid source SHA")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    base = git("rev-parse", "refs/remotes/origin/main")
    if git("rev-parse", "HEAD") != base or git("status", "--porcelain"):
        raise ValueError("Expected a clean clone of GitOps main")
    edits = plan_images(repo, release_file)
    for path, contents in edits.items():
        service = path.parent.name.removeprefix("smartlab-")
        branch = f"release/staging-{sha}-{service}"
        ref = f"refs/heads/{branch}"
        rel = path.relative_to(repo).as_posix()
        if git("ls-remote", "--heads", "origin", ref):
            git("fetch", "--no-tags", "origin", ref)
            existing = git("show", f"FETCH_HEAD:{rel}")
            if re.findall(r"^image:.*$", existing, re.M) != re.findall(r"^image:.*$", contents, re.M):
                raise ValueError(f"Existing branch has a different {service} image")
            print(f"Already proposed {branch}")
            continue
        if path.read_text(encoding="utf-8") == contents:
            print(f"{service} already uses this digest")
            continue
        git("switch", "--create", branch, base)
        path.write_text(contents, encoding="utf-8")
        git("add", "--", rel)
        if git("diff", "--cached", "--name-only", base) != rel:
            raise ValueError("Unexpected release diff")
        git("-c", "user.name=SmartLab Release", "-c", "user.email=smartlab-release@users.noreply.github.com",
            "commit", "-m", f"Deploy {service} to staging from {sha[:12]}")
        git("push", "origin", f"HEAD:{ref}")
        git("switch", "--detach", base)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--propose":
        propose(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
    elif len(sys.argv) == 3:
        update_images(Path(sys.argv[1]), Path(sys.argv[2]))
    else:
        raise SystemExit("Expected REPO TSV or --propose REPO TSV SHA")
