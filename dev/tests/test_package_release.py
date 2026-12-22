# SPDX-License-Identifier: MIT
"""G-172: public packages carry a version, a change note and a license, and follow SemVer.

Acceptance (requirements.json, G-172):
1. Every published package has a version number, a change note and a license file.
2. The release step fails when the license file is missing.
3. The major version grows only for an incompatible change.

K-65 (distribution model) is still open. The release step therefore refuses to publish.
"""

import contextlib
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "dev/package_release.py"
MANIFEST = ROOT / "dev/public_packages.json"

MIT_TEXT = "MIT License\n\nPermission is hereby granted, free of charge, to any person\n"


def load_module():
    spec = importlib.util.spec_from_file_location("package_release", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_package(root, *, version="1.2.0", license_text=MIT_TEXT, changelog=None, license_files=True):
    package = root / "libs/demo"
    package.mkdir(parents=True, exist_ok=True)
    files = 'license-files = ["LICENSE"]\n' if license_files else ""
    (package / "pyproject.toml").write_text(
        f'[project]\nname = "demo"\nversion = "{version}"\nlicense = "MIT"\n{files}',
        encoding="utf-8",
    )
    if license_text is not None:
        (package / "LICENSE").write_text(license_text, encoding="utf-8")
    if changelog is None:
        changelog = f"# demo\n\n## {version}\n\n### Eklenenler\n\n- First release.\n"
    if changelog is not False:
        (package / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    manifest = {
        "publish_allowed": False,
        "blocked_by": "K-65",
        "packages": [
            {
                "path": "libs/demo",
                "name": "demo",
                "registry": "pypi",
                "license_file": "LICENSE",
                "changelog": "CHANGELOG.md",
            }
        ],
    }
    (root / "dev").mkdir(exist_ok=True)
    (root / "dev/public_packages.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest


class PackageStateTests(unittest.TestCase):
    def setUp(self):
        self.module = load_module()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def problems(self, **kwargs):
        manifest = write_package(self.root, **kwargs)
        return self.module.check_packages(self.root, manifest)

    def test_complete_package_passes(self):
        self.assertEqual(self.problems(), [])

    def test_missing_license_file_fails(self):
        problems = self.problems(license_text=None)
        self.assertTrue(any("license file" in problem for problem in problems), problems)

    def test_empty_license_file_fails(self):
        self.assertTrue(self.problems(license_text="  \n"))

    def test_license_not_shipped_in_the_package_fails(self):
        problems = self.problems(license_files=False)
        self.assertTrue(any("license-files" in problem for problem in problems), problems)

    def test_missing_changelog_fails(self):
        problems = self.problems(changelog=False)
        self.assertTrue(any("change note" in problem for problem in problems), problems)

    def test_changelog_without_the_current_version_fails(self):
        problems = self.problems(changelog="# demo\n\n## 1.1.0\n\n- Old.\n")
        self.assertTrue(any("1.2.0" in problem for problem in problems), problems)

    def test_invalid_version_fails(self):
        for version in ("1.2", "v1.2.0", "01.2.0", "1.2.0.1"):
            with self.subTest(version=version):
                problems = self.problems(version=version, changelog=f"## {version}\n\n- x\n")
                self.assertTrue(any("version" in problem for problem in problems), problems)

    def test_package_folder_must_exist(self):
        manifest = write_package(self.root)
        manifest["packages"][0]["path"] = "libs/missing"
        self.assertTrue(self.module.check_packages(self.root, manifest))


class SemverRuleTests(unittest.TestCase):
    def setUp(self):
        self.module = load_module()

    def rule(self, old, new, *, breaking):
        entry = "### Uyumsuz değişiklikler\n\n- Removed x.\n" if breaking else "### Eklenenler\n\n- Added y.\n"
        return self.module.check_version_change("demo", old, new, entry)

    def test_unchanged_version_passes(self):
        self.assertEqual(self.rule("1.2.0", "1.2.0", breaking=False), [])

    def test_major_bump_with_an_incompatible_change_passes(self):
        self.assertEqual(self.rule("1.2.0", "2.0.0", breaking=True), [])

    def test_major_bump_without_an_incompatible_change_fails(self):
        self.assertTrue(self.rule("1.2.0", "2.0.0", breaking=False))
        self.assertTrue(self.rule("0.4.0", "1.0.0", breaking=False))

    def test_incompatible_change_without_a_major_bump_fails(self):
        self.assertTrue(self.rule("1.2.0", "1.3.0", breaking=True))
        self.assertTrue(self.rule("1.2.0", "1.2.1", breaking=True))

    def test_minor_and_patch_bumps_pass_without_an_incompatible_change(self):
        self.assertEqual(self.rule("1.2.0", "1.3.0", breaking=False), [])
        self.assertEqual(self.rule("1.2.0", "1.2.1", breaking=False), [])

    def test_zero_major_incompatible_change_needs_a_minor_bump(self):
        # SemVer 0.x: the minor number carries incompatible changes until 1.0.0.
        self.assertEqual(self.rule("0.1.0", "0.2.0", breaking=True), [])
        self.assertTrue(self.rule("0.1.0", "0.1.1", breaking=True))

    def test_version_must_not_go_down_or_skip(self):
        self.assertTrue(self.rule("1.2.0", "1.1.0", breaking=False))
        self.assertTrue(self.rule("1.2.0", "1.4.0", breaking=False))
        self.assertTrue(self.rule("1.2.0", "1.3.1", breaking=False))
        self.assertTrue(self.rule("1.2.0", "3.0.0", breaking=True))

    def test_english_breaking_heading_is_also_read(self):
        entry = "### Breaking changes\n\n- Removed x.\n"
        self.assertEqual(self.module.check_version_change("demo", "1.0.0", "2.0.0", entry), [])

    def test_changelog_entry_stops_at_the_next_version(self):
        text = "## 2.0.0\n\n### Eklenenler\n\n- y\n\n## 1.0.0\n\n### Uyumsuz değişiklikler\n\n- x\n"
        entry = self.module.changelog_entry(text, "2.0.0")
        self.assertNotIn("Uyumsuz", entry)
        self.assertIsNone(self.module.changelog_entry(text, "3.0.0"))


class BaseComparisonTests(unittest.TestCase):
    """The CI gate compares each package with the target commit."""

    def setUp(self):
        self.module = load_module()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "commit.gpgsign", "false")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", *args],
            cwd=self.root, check=True, capture_output=True, text=True,
        ).stdout.strip()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "state")
        return self.git("rev-parse", "HEAD")

    def test_major_bump_without_incompatible_change_fails_against_base(self):
        write_package(self.root, version="1.0.0")
        base = self.commit()
        manifest = write_package(
            self.root, version="2.0.0", changelog="## 2.0.0\n\n### Eklenenler\n\n- y\n\n## 1.0.0\n\n- x\n"
        )
        problems = self.module.check_against_base(self.root, manifest, base)
        self.assertTrue(any("major" in problem for problem in problems), problems)

    def test_minor_bump_passes_against_base(self):
        write_package(self.root, version="1.0.0")
        base = self.commit()
        manifest = write_package(
            self.root, version="1.1.0", changelog="## 1.1.0\n\n### Eklenenler\n\n- y\n\n## 1.0.0\n\n- x\n"
        )
        self.assertEqual(self.module.check_against_base(self.root, manifest, base), [])

    def test_new_package_has_no_base_version(self):
        (self.root / "README").write_text("x", encoding="utf-8")
        base = self.commit()
        manifest = write_package(self.root, version="0.1.0")
        self.assertEqual(self.module.check_against_base(self.root, manifest, base), [])


class ReleaseStepTests(unittest.TestCase):
    def setUp(self):
        self.module = load_module()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.module.main(["--root", str(self.root), *args])
        return code, out.getvalue() + err.getvalue()

    def test_release_step_fails_without_license(self):
        write_package(self.root, license_text=None)
        code, output = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("license file", output)

    def test_check_passes_for_a_complete_package(self):
        write_package(self.root)
        self.assertEqual(self.run_main()[0], 0)

    def test_publish_is_refused_while_k65_is_open(self):
        write_package(self.root)
        code, output = self.run_main("--publish")
        self.assertEqual(code, 1)
        self.assertIn("K-65", output)

    def test_publish_runs_the_checks_first(self):
        write_package(self.root, license_text=None)
        code, output = self.run_main("--publish")
        self.assertEqual(code, 1)
        self.assertIn("license file", output)


class RepositoryStateTests(unittest.TestCase):
    """The real package list of this repository passes the checks."""

    def test_manifest_keeps_publishing_closed_until_k65(self):
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertIs(manifest["publish_allowed"], False)
        self.assertEqual(manifest["blocked_by"], "K-65")
        self.assertTrue(manifest["packages"])

    def test_every_public_package_passes(self):
        module = load_module()
        manifest = module.load_manifest(ROOT)
        self.assertEqual(module.check_packages(ROOT, manifest), [])

    def test_wrapper_runs_the_check(self):
        wrapper = ROOT / "dev/bin/package-release-check"
        self.assertTrue(wrapper.is_file())
        run = subprocess.run([str(wrapper)], cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
