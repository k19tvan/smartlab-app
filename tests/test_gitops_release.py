from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
import unittest

release = run_path(str(Path(__file__).resolve().parents[1] / "ops" / "update-gitops-images.py"))
registry = release["REGISTRY"]
update_images = release["update_images"]


class GitOpsReleaseTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name)
        self.apps = self.repo / "apps" / "smoke"
        self.apps.mkdir(parents=True)
        self.web = self.apps / "deployment-web.yaml"
        self.core = self.apps / "deployment-core.yaml"
        self.web.write_text(f"  image: {registry}/smartlab-web:old\n")
        self.core.write_text(f"  image: {registry}/smartlab-core:old\n")
        self.release_file = self.repo / "images.tsv"

    def test_web_release_preserves_core(self):
        image = f"{registry}/smartlab-web@sha256:" + "a" * 64
        self.release_file.write_text(f"web\t{image}\n")
        before = self.core.read_bytes()
        update_images(self.repo, self.release_file)
        self.assertEqual(self.web.read_text(), f"  image: {image}\n")
        self.assertEqual(self.core.read_bytes(), before)

    def test_invalid_second_image_leaves_first_unchanged(self):
        image = f"{registry}/smartlab-web@sha256:" + "a" * 64
        self.release_file.write_text(f"web\t{image}\ncore\tinvalid\n")
        before = self.web.read_bytes()
        with self.assertRaisesRegex(ValueError, "Invalid image digest"):
            update_images(self.repo, self.release_file)
        self.assertEqual(self.web.read_bytes(), before)

    def test_empty_release_is_rejected(self):
        self.release_file.write_text("")
        with self.assertRaisesRegex(ValueError, "No images"):
            update_images(self.repo, self.release_file)
