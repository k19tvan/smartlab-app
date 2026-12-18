"""Update only the image declarations owned by the SmartLab release workflow."""

import re
import sys
from pathlib import Path

REGISTRY = "735750518195.dkr.ecr.ap-southeast-2.amazonaws.com"
SERVICES = {"web", "core", "recorder", "backup"}


def update_images(repo: Path, release_file: Path) -> None:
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
        pattern = rf"^(image:[ \t]+){re.escape(prefix)}(?::[^\s]+|@sha256:[a-f0-9]{{64}})[ \t]*$"
        if service in ("recorder", "backup") and 'image: ""' in contents.splitlines():
            if len(re.findall(r"^image:", contents, flags=re.MULTILINE)) != 1:
                raise ValueError(f"Ambiguous {service} image")
            pattern = r'^(image: )""$'
        updated, count = re.subn(pattern, lambda match: match[1] + image, contents, flags=re.MULTILINE)
        if count != 1:
            raise ValueError(f"Expected exactly one image declaration in {path.name}")
        edits[path] = updated

    if not edits:
        raise ValueError("No images to promote")
    for path, contents in edits.items():
        path.write_text(contents, encoding="utf-8")


if __name__ == "__main__":
    update_images(Path(sys.argv[1]), Path(sys.argv[2]))
