# SPDX-License-Identifier: MIT
"""Release tests for the edge behind the proxy of the server (AJA-6832, split out in CC-P523).

bin/deploy sends the inner edge files, and check-deploy still takes an older release without them.
"""

import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import release  # noqa: E402
import test_tenantless  # noqa: E402
from test_edge_behind_host_proxy import DEPLOY, EDGE_FILES, HOST_TEMPLATE, RUN  # noqa: E402


class DeployFromJenkins(unittest.TestCase):
    FAKE = test_tenantless.DeployFromJenkins.FAKE
    setUp = test_tenantless.DeployFromJenkins.setUp
    answers = test_tenantless.DeployFromJenkins.answers
    run_script = test_tenantless.DeployFromJenkins.run_script

    def test_deploy_sends_the_inner_edge_files(self):
        finished = self.run_script("deploy")
        self.assertEqual(finished.returncode, 0, finished.stderr)
        sent = [word for line in self.log.read_text().splitlines() if line.startswith("scp")
                for word in line.split("\t")]
        for path in EDGE_FILES:
            self.assertTrue(any(word.endswith("/" + path.name) for word in sent), path.name)
        self.assertFalse(any(word.endswith("/" + HOST_TEMPLATE.name) for word in sent))

    # Review of PR 263, finding 1: a release built before this change has no inner edge files.
    # It still goes to beta, rc and prod, and a rollback may send it again.
    def test_deploy_sends_an_older_release_without_the_inner_edge_files(self):
        older_release(self.release)
        finished = self.deploy_to("beta")
        self.assertEqual(finished.returncode, 0, finished.stderr)
        sent = [word for line in self.log.read_text().splitlines() if line.startswith("scp")
                for word in line.split("\t")]
        self.assertTrue(any(word.endswith("/edge.yaml") for word in sent))
        for path in EDGE_FILES:
            self.assertFalse(any(word.endswith("/" + path.name) for word in sent), path.name)

    # Second review of PR 263, finding 1: the apply script of an older release knows no edge mode.
    # On alpha it would replace the edge behind the proxy of the server with the public edge.
    def test_an_older_release_never_reaches_an_environment_behind_the_server_proxy(self):
        older_release(self.release)
        finished = self.run_script("deploy")
        self.assertNotEqual(finished.returncode, 0)
        self.assertIn("ATONOTA_EDGE_MODE", finished.stderr)
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        self.assertFalse(any(line.startswith(("scp", "ssh")) for line in calls))

    def deploy_to(self, env):
        """bin/deploy to another environment; the release holds the images every environment needs."""
        components = {name: {"image": f"ghcr.io/karacaismail/atonota-{name}@sha256:{'a' * 64}"}
                      for name in release.REQUIRED["backend"]}
        self.manifest = release.new_manifest("backend", "a" * 40, 4, components)
        (self.release / "release.json").write_text(json.dumps(self.manifest))
        self.environment = {**os.environ, "PATH": f"{self.folder / 'bin'}:{os.environ['PATH']}",
                            "FAKE_LOG": str(self.log), "FAKE_RELEASE_ID": self.manifest["release_id"]}
        return RUN(self, DEPLOY / "bin" / "deploy", env, str(self.release), FAKE_ANSWERS=self.answers())


def older_release(folder):
    """Turn a packed release into one built before AJA-6832: no inner edge files, no edge lines."""
    packed = folder / "deploy"
    listing = release.read_json(packed / "files.json")
    for path in EDGE_FILES:
        name = f"compose/{path.name}"
        (packed / name).unlink()
        del listing["files"][name]
    for path in sorted((packed / "environments").glob("*.env")):
        path.write_text(re.sub(r"(?m)^ATONOTA_EDGE_[A-Z_]+=.*\n", "", path.read_text(encoding="utf-8")), encoding="utf-8")
        listing["files"][f"environments/{path.name}"] = release.sha256_of(path)
    release.write_json(listing, packed / "files.json")


class OlderRelease(unittest.TestCase):
    """Line 17 and finding 1: check-deploy takes a release built before the inner edge files."""

    environment = dict(os.environ)

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        components = {name: {"image": f"ghcr.io/karacaismail/atonota-{name}@sha256:{'a' * 64}"}
                      for name in ("keycloak", "identity-sync")}
        release.write_json(release.new_manifest("backend", "a" * 40, 4, components), self.folder / "release.json")
        release.pack_deploy(DEPLOY, self.folder, "a" * 40)

    def test_a_new_release_carries_the_inner_edge_files(self):
        listed = release.read_json(self.folder / "deploy" / "files.json")["files"]
        for path in EDGE_FILES:
            self.assertIn(f"compose/{path.name}", listed)
        release.check_deploy(self.folder)

    def test_an_older_release_passes_the_check(self):
        older_release(self.folder)
        release.check_deploy(self.folder)
        printed = RUN(self, sys.executable, "-I", str(DEPLOY / "release.py"), "check-deploy", str(self.folder))
        self.assertEqual(printed.returncode, 0, printed.stderr)

    def test_a_release_that_asks_for_the_inner_edge_needs_its_files(self):
        packed = self.folder / "deploy"
        listing = release.read_json(packed / "files.json")
        for path in EDGE_FILES:
            with self.subTest(file=path.name):
                name = f"compose/{path.name}"
                kept = (packed / name).read_bytes()
                (packed / name).unlink()
                digest = listing["files"].pop(name)
                release.write_json(listing, packed / "files.json")
                with self.assertRaisesRegex(release.ReleaseError, path.name):
                    release.check_deploy(self.folder)
                (packed / name).write_bytes(kept)
                listing["files"][name] = digest
                release.write_json(listing, packed / "files.json")

    def test_pack_still_needs_the_inner_edge_files(self):
        source = self.folder / "source"
        shutil.copytree(DEPLOY, source / "deploy", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        shutil.copy(release.BRAND_FILE, source / release.BRAND_FILE.name)
        (source / "deploy" / "compose" / "Caddyfile.inner").unlink()
        with self.assertRaisesRegex(release.ReleaseError, "Caddyfile.inner"):
            release.pack_deploy(source / "deploy", self.folder / "out", "a" * 40)


if __name__ == "__main__":
    unittest.main()
