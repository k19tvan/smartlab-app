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
        charts = self.repo / "charts"
        self.web = charts / "smartlab-web" / "values-staging.yaml"
        self.core = charts / "smartlab-core" / "values-staging.yaml"
        for path in (self.web, self.core):
            path.parent.mkdir(parents=True)
        self.web.write_text(f"image: {registry}/smartlab-web:old\n")
        self.core.write_text(f"image: {registry}/smartlab-core:old\n")
        self.release_file = self.repo / "images.tsv"

    def test_backup_first_release_stays_suspended(self):
        path = self.repo / "charts/smartlab-backup/values-staging.yaml"
        path.parent.mkdir()
        path.write_text('image: ""\nbackup:\n  suspend: true\n')
        image = f"{registry}/smartlab-backup@sha256:" + "b" * 64
        self.release_file.write_text(f"backup\t{image}\n")
        update_images(self.repo, self.release_file)
        self.assertEqual(path.read_text(), f"image: {image}\nbackup:\n  suspend: true\n")

    def test_web_release_preserves_core(self):
        image = f"{registry}/smartlab-web@sha256:" + "a" * 64
        self.release_file.write_text(f"web\t{image}\n")
        before = self.core.read_bytes()
        update_images(self.repo, self.release_file)
        self.assertEqual(self.web.read_text(), f"image: {image}\n")
        self.assertEqual(self.core.read_bytes(), before)

    def test_invalid_second_image_leaves_first_unchanged(self):
        image = f"{registry}/smartlab-web@sha256:" + "a" * 64
        self.release_file.write_text(f"web\t{image}\ncore\tinvalid\n")
        before = self.web.read_bytes()
        with self.assertRaisesRegex(ValueError, "Invalid image digest"):
            update_images(self.repo, self.release_file)
        self.assertEqual(self.web.read_bytes(), before)

    def test_both_digests_preserve_storage_and_smoke(self):
        smoke = self.repo / "apps" / "smoke" / "deployment-web.yaml"
        smoke.parent.mkdir(parents=True)
        smoke.write_text(f"  image: {registry}/smartlab-web:old\n")
        before = smoke.read_bytes()
        web = f"{registry}/smartlab-web@sha256:" + "b" * 64
        core = f"{registry}/smartlab-core@sha256:" + "c" * 64
        self.core.write_text(f"image: {registry}/smartlab-core@sha256:{'d'*64}\nhistoryClaim: history-pvc\n")
        self.release_file.write_text(f"web\t{web}\ncore\t{core}\n")
        for _ in range(2):
            update_images(self.repo, self.release_file)
        self.assertEqual(self.core.read_text(), f"image: {core}\nhistoryClaim: history-pvc\n")
        self.assertEqual(self.web.read_text(), f"image: {web}\n")
        self.assertEqual(smoke.read_bytes(), before)

    def test_first_and_subsequent_recorder_releases(self):
        path = self.repo / "charts" / "smartlab-recorder" / "values-staging.yaml"
        path.parent.mkdir()
        path.write_text('image: ""\nvideoClaim: video-pvc\n')
        before = self.web.read_bytes(), self.core.read_bytes()
        for digit in ("a", "b"):
            image = f"{registry}/smartlab-recorder@sha256:" + digit * 64
            self.release_file.write_text(f"recorder\t{image}\n")
            update_images(self.repo, self.release_file)
            self.assertEqual(path.read_text(), f"image: {image}\nvideoClaim: video-pvc\n")
        self.assertEqual(before, (self.web.read_bytes(), self.core.read_bytes()))

    def test_empty_release_is_rejected(self):
        self.release_file.write_text("")
        with self.assertRaisesRegex(ValueError, "No images"):
            update_images(self.repo, self.release_file)
