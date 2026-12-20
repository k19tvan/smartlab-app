from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
import subprocess
import unittest

release = run_path(str(Path(__file__).resolve().parents[1] / "ops" / "update-gitops-images.py"))
registry = release["REGISTRY"]
update_images = release["update_images"]
propose = release["propose"]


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

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def commit_charts(self):
        self.git("add", "charts")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "Update charts")

    def publisher_clone(self):
        self.git("init", "-b", "main")
        self.commit_charts()
        clone = self.repo / "publisher"
        self.git("clone", "--single-branch", "--branch", "main", ".", str(clone))
        return clone

    def test_separate_staging_branches_share_base_and_retry(self):
        sha = "a" * 40
        clone = self.publisher_clone()
        base = self.git("rev-parse", "main")
        images = {name: f"{registry}/smartlab-{name}@sha256:" + char * 64
                  for name, char in [("web", "b"), ("core", "c")]}
        self.release_file.write_text("".join(f"{svc}\t{img}\n" for svc, img in images.items()))
        propose(clone, self.release_file, sha)
        refs = self.git("show-ref", "--heads")
        for svc, image in images.items():
            branch = f"release/staging-{sha}-{svc}"
            path = f"charts/smartlab-{svc}/values-staging.yaml"
            self.assertEqual(self.git("rev-parse", branch + "^"), base)
            self.assertEqual(self.git("diff", "--name-only", "main", branch), path)
            self.assertEqual(self.git("show", f"{branch}:{path}"), "image: " + image)
        with redirect_stdout(StringIO()):
            propose(clone, self.release_file, sha)
        self.assertEqual(self.git("show-ref", "--heads"), refs)
        self.assertEqual(self.git("rev-parse", "main"), base)
        self.release_file.write_text(f"web\t{images['web']}\ncore\t{images['core'][:-1]}d\n")
        with redirect_stdout(StringIO()), self.assertRaisesRegex(ValueError, "different core image"):
            propose(clone, self.release_file, sha)
        self.assertEqual(self.git("show-ref", "--heads"), refs)

    def test_shallow_retry_checks_branch_from_older_main_and_warns_about_pr(self):
        sha = "a" * 40
        self.web.write_text(f"image: {registry}/smartlab-web@sha256:{'0'*64}\n")
        image = f"{registry}/smartlab-web@sha256:" + "b" * 64
        self.release_file.write_text(f"web\t{image}\n")
        propose(self.publisher_clone(), self.release_file, sha)
        self.core.write_text(f"image: {registry}/smartlab-core@sha256:{'c'*64}\n")
        self.commit_charts()
        refs = self.git("show-ref", "--heads")
        clone = self.repo / "retry"
        self.git("clone", "--no-local", "--depth=1", "--branch", "main", ".", str(clone))
        self.assertEqual(self.git("-C", str(clone), "rev-parse", "--is-shallow-repository"), "true")
        output = StringIO()
        with redirect_stdout(output):
            propose(clone, self.release_file, sha)
        self.assertIn(f"release/staging-{sha}-web already exists. Verify the GitOps PR", output.getvalue())
        self.assertEqual(self.git("show-ref", "--heads"), refs)

    def test_retry_after_merge_skips_matching_digest(self):
        sha = "a" * 40
        image = f"{registry}/smartlab-web@sha256:" + "b" * 64
        self.release_file.write_text(f"web\t{image}\n")
        propose(self.publisher_clone(), self.release_file, sha)
        self.git("merge", "--ff-only", f"release/staging-{sha}-web")
        clone = self.repo / "retry"
        self.git("clone", "--single-branch", "--branch", "main", ".", str(clone))
        output = StringIO()
        with redirect_stdout(output):
            propose(clone, self.release_file, sha)
        self.assertEqual(output.getvalue().strip(), "web already uses this digest")

    def test_retry_rejects_unrelated_changes_without_overwriting_branch(self):
        sha = "a" * 40
        image = f"{registry}/smartlab-web@sha256:" + "b" * 64
        self.release_file.write_text(f"web\t{image}\n")
        clone = self.publisher_clone()
        propose(clone, self.release_file, sha)
        self.git("switch", f"release/staging-{sha}-web")
        for path, message in [(self.web, "outside the image"), (self.core, "Expected only")]:
            with self.subTest(path=path):
                previous = path.read_text()
                path.write_text(previous + "replicaCount: 3\n")
                self.commit_charts()
                refs = self.git("show-ref", "--heads")
                with self.assertRaisesRegex(ValueError, message):
                    propose(clone, self.release_file, sha)
                self.assertEqual(self.git("show-ref", "--heads"), refs)
                path.write_text(previous)

    def test_invalid_batch_never_pushes_first_service(self):
        clone = self.publisher_clone()
        image = f"{registry}/smartlab-web@sha256:" + "b" * 64
        for other in ("core\tinvalid", f"web\t{image}"):
            self.release_file.write_text(f"web\t{image}\n{other}\n")
            with self.assertRaises(ValueError):
                propose(clone, self.release_file, "a" * 40)
            self.assertEqual(self.git("branch", "--format=%(refname:short)"), "main")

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
