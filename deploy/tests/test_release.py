"""Tests for the release manifest and the promotion rules (docs/dagitim/ortamlar.md).

Run from the repository root:
    python3 -I -m unittest discover -s deploy/tests
"""

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEPLOY))

import release  # noqa: E402

COMMIT = "0123456789abcdef0123456789abcdef01234567"
DIGEST = "sha256:" + "a" * 64
# The retired login host form (O-51). It is built here so that a repository search finds no use.
OLD_LOGIN_PREFIX = "api." + "login."


def image(name):
    return f"ghcr.io/karacaismail/atonota-{name}@{DIGEST}"


def backend_manifest(**overrides):
    components = {name: {"image": image(name)} for name in release.REQUIRED["backend"]}
    manifest = release.new_manifest("backend", COMMIT, 7, components)
    manifest.update(overrides)
    return manifest


def web_manifest():
    return release.new_manifest(
        "web",
        COMMIT,
        3,
        {"panel": {"file": f"atonota-web-{COMMIT[:12]}.tar.gz", "sha256": "b" * 64}},
    )


class EnvironmentFiles(unittest.TestCase):
    def test_four_environments_form_one_chain(self):
        environments = release.load_environments()
        self.assertEqual(list(environments), ["alpha", "beta", "rc", "prod"])
        self.assertEqual(
            [environments[name]["ATONOTA_PREVIOUS_ENV"] for name in environments],
            ["", "alpha", "beta", "rc"],
        )

    def test_host_names_follow_the_domain_map(self):
        brand = release.load_brand()
        for name, settings in release.load_environments().items():
            domain = brand["BRAND_DOMAIN"]
            base = domain if name == "prod" else f"{name}.{domain}"
            identity = brand["IDENTITY_DOMAIN"]
            id_base = identity if name == "prod" else f"{name}.{identity}"
            self.assertEqual(settings["ATONOTA_BASE_HOST"], base)
            # The identity product has its own domain; platform hosts keep BRAND_DOMAIN (AJA-4396).
            self.assertEqual(settings["ATONOTA_ID_BASE_HOST"], id_base)
            # The prefixes are brand settings (decision 0024, section 3.1).
            self.assertEqual(settings["ATONOTA_ID_HOST"], f"{brand['IDENTITY_LOGIN_PREFIX']}.{id_base}")
            self.assertEqual(settings["ATONOTA_ID_API_HOST"], f"{brand['IDENTITY_API_PREFIX']}.{id_base}")
            self.assertEqual(settings["ATONOTA_PRESS_HOST"], f"{brand['PLATFORM_PRESS_PREFIX']}.{base}")
            self.assertEqual(settings["ATONOTA_TENANT_ZONE"], f"{brand['PLATFORM_TENANT_PREFIX']}.{base}")
            for site in settings["ATONOTA_TENANT_SITES"].split():
                self.assertTrue(site.endswith("." + settings["ATONOTA_TENANT_ZONE"]), site)

    def test_prod_identity_hosts_stay_as_recorded(self):
        # The identity domain decision replaces the address rule of O-51 (AJA-4396).
        prod = release.load_environments()["prod"]
        identity = release.load_brand()["IDENTITY_DOMAIN"]
        self.assertEqual(prod["ATONOTA_ID_BASE_HOST"], identity)
        self.assertEqual(prod["ATONOTA_ID_HOST"], "login." + identity)
        self.assertEqual(prod["ATONOTA_ID_API_HOST"], "api." + identity)

    def test_identity_hosts_are_not_under_the_platform_domain(self):
        # The old O-51 login form under the platform base gets no alias or redirect (AJA-4396, section 3.5).
        for name, settings in release.load_environments().items():
            for host in settings.values():
                self.assertNotIn(OLD_LOGIN_PREFIX, host, name)

    def test_jenkins_host_stays_on_the_platform_domain(self):
        # Platform hosts do not move with the identity domain (AJA-4396, section 4).
        text = (DEPLOY.parent / "docs" / "dagitim" / "ortamlar.md").read_text(encoding="utf-8")
        self.assertIn("`ci.<BRAND_DOMAIN>`", text)
        self.assertNotIn("ci.<IDENTITY_DOMAIN>", text)
        self.assertIn("| Press | `press.alpha.<BRAND_DOMAIN>`", text)

    def test_keycloak_hostname_is_the_login_host(self):
        # The issuer of the discovery document follows KC_HOSTNAME (AJA-4396, section 3.2).
        stack = (DEPLOY / "compose" / "stack.yaml").read_text()
        self.assertIn("KC_HOSTNAME: https://${ATONOTA_ID_HOST:?}", stack)

    def test_old_identity_host_names_are_gone(self):
        # O-51: the old id.* names get no alias or redirect.
        for name, settings in release.load_environments().items():
            for value in settings.values():
                self.assertFalse(value.startswith("id.") or " id." in value, f"{name}: {value}")

    def load_with_fake_brand(self, folder, brand_domain, identity_domain):
        # A fake brand file in a temporary folder; the real brand.env is never changed.
        path = Path(folder) / f"{brand_domain}-{identity_domain}.env"
        path.write_text(
            f"PRODUCT_NAME=Example\nBRAND_DOMAIN={brand_domain}\nIDENTITY_DOMAIN={identity_domain}\n",
            encoding="utf-8",
        )
        return release.load_environments(brand_file=path)

    def test_brand_domain_and_identity_domain_change_independently(self):
        # Two products, two domains (AJA-4446, AJA-4496). Each domain moves only its own hosts.
        identity_keys = ("ATONOTA_ID_BASE_HOST", "ATONOTA_ID_HOST", "ATONOTA_ID_API_HOST")
        platform_keys = (
            "ATONOTA_BASE_HOST",
            "ATONOTA_PRESS_HOST",
            "ATONOTA_TENANT_ZONE",
            "ATONOTA_TENANT_SITES",
        )
        with tempfile.TemporaryDirectory() as folder:
            start = self.load_with_fake_brand(folder, "platform-a.test", "identity-a.test")
            new_brand = self.load_with_fake_brand(folder, "platform-b.test", "identity-a.test")
            new_identity = self.load_with_fake_brand(folder, "platform-a.test", "identity-b.test")
        self.assertEqual(list(start), list(release.ORDER))
        for name in release.ORDER:
            with self.subTest(env=name, changed="BRAND_DOMAIN"):
                for key in identity_keys:
                    self.assertEqual(new_brand[name][key], start[name][key], key)
                for key in platform_keys:
                    self.assertNotEqual(new_brand[name][key], start[name][key], key)
                    self.assertIn("platform-b.test", new_brand[name][key], key)
            with self.subTest(env=name, changed="IDENTITY_DOMAIN"):
                for key in platform_keys:
                    self.assertEqual(new_identity[name][key], start[name][key], key)
                for key in identity_keys:
                    self.assertNotEqual(new_identity[name][key], start[name][key], key)
                    self.assertIn("identity-b.test", new_identity[name][key], key)

    def test_release_candidate_and_prod_are_strict(self):
        environments = release.load_environments()
        for name in ("rc", "prod"):
            self.assertEqual(environments[name]["ATONOTA_REQUIRE_ALL_COMPONENTS"], "1")
            self.assertEqual(environments[name]["ATONOTA_REQUIRE_OFFSITE_BACKUP"], "1")
            self.assertEqual(environments[name]["ATONOTA_AUTO_RESTORE_ON_FAILURE"], "0")

    def test_press_switch_is_off_where_press_is_not_safe(self):
        # Blocker E-2: remote/backup, remote/restore and remote/apply do not cover the Press site
        # yet, so rc and prod never run Press (review finding B2).
        environments = release.load_environments()
        for name, settings in environments.items():
            self.assertIn(settings["ATONOTA_PRESS_ENABLED"], ("0", "1"), name)
        for name in ("rc", "prod"):
            self.assertEqual(environments[name]["ATONOTA_PRESS_ENABLED"], "0")

    def test_press_switch_on_in_rc_or_prod_is_refused(self):
        for name in ("rc", "prod"):
            with tempfile.TemporaryDirectory() as folder:
                for env in release.ORDER:
                    text = (DEPLOY / "environments" / f"{env}.env").read_text()
                    if env == name:
                        text = text.replace("ATONOTA_PRESS_ENABLED=0", "ATONOTA_PRESS_ENABLED=1")
                    (Path(folder) / f"{env}.env").write_text(text)
                with self.subTest(env=name), self.assertRaisesRegex(release.ReleaseError, "ATONOTA_PRESS_ENABLED"):
                    release.load_environments(folder)

    def test_press_switch_must_be_zero_or_one(self):
        with tempfile.TemporaryDirectory() as folder:
            for env in release.ORDER:
                text = (DEPLOY / "environments" / f"{env}.env").read_text()
                if env == "alpha":
                    text = text.replace("ATONOTA_PRESS_ENABLED=0", "ATONOTA_PRESS_ENABLED=yes")
                (Path(folder) / f"{env}.env").write_text(text)
            with self.assertRaisesRegex(release.ReleaseError, "ATONOTA_PRESS_ENABLED"):
                release.load_environments(folder)

    def test_prod_never_shares_a_server_with_alpha_or_beta(self):
        environments = release.load_environments()
        others = {environments[name]["ATONOTA_SSH_HOST"] for name in ("alpha", "beta")}
        self.assertNotIn(environments["prod"]["ATONOTA_SSH_HOST"], others)
        self.assertNotIn(environments["rc"]["ATONOTA_SSH_HOST"], others)

    def test_rc_and_prod_share_the_press_server(self):
        # HZ-42 correction of 2 December 2026 (AJA-5842, AJA-6446): rc and prod run on the
        # existing Press server. Only their subdomains differ. Users and keys stay apart.
        environments = release.load_environments()
        self.assertEqual(environments["rc"]["ATONOTA_SSH_HOST"], environments["prod"]["ATONOTA_SSH_HOST"])
        self.assertNotEqual(environments["rc"]["ATONOTA_SSH_USER"], environments["prod"]["ATONOTA_SSH_USER"])
        self.assertNotEqual(environments["rc"]["ATONOTA_BASE_HOST"], environments["prod"]["ATONOTA_BASE_HOST"])
        for name in ("rc", "prod"):
            self.assertNotRegex(environments[name]["ATONOTA_SSH_HOST"], r"^[0-9.]+$", name)

    def test_a_server_shared_with_prod_needs_the_prod_approvers(self):
        # A deploy user can reach every environment on its server (docker group). So the
        # approval of an environment that shares the prod server is the prod approval.
        environments = release.load_environments()
        self.assertEqual(release.approver_group(environments, "prod"), "atonota-release-managers")
        self.assertEqual(release.approver_group(environments, "rc"), "atonota-release-managers")
        self.assertEqual(release.approver_group(environments, "beta"), "atonota-deployers")
        self.assertEqual(release.approver_group(environments, "alpha"), "atonota-deployers")
        environments["rc"] = dict(environments["rc"], ATONOTA_SSH_HOST="rc-only-server")
        self.assertEqual(release.approver_group(environments, "rc"), "atonota-deployers")

    def test_the_approvers_command_prints_the_group(self):
        # The command runs in this process. promote.Jenkinsfile calls the same main().
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(release.main(["approvers", "rc"]), 0)
        self.assertEqual(output.getvalue(), "atonota-release-managers\n")

    def test_alpha_and_beta_run_on_b3d(self):
        # HZ-42 decision of 2 December 2026 (AJA-6446): alpha and beta run on b3d.
        # Only the Tailscale name is written. An IP address never enters the repository.
        environments = release.load_environments()
        for name in ("alpha", "beta"):
            host = environments[name]["ATONOTA_SSH_HOST"]
            self.assertEqual(host, "b3d.tail943ef4.ts.net", name)
            self.assertNotRegex(host, r"^[0-9.]+$", name)
        for name in ("rc", "prod"):
            self.assertNotEqual(environments[name]["ATONOTA_SSH_HOST"], "b3d.tail943ef4.ts.net", name)

    def test_each_environment_has_its_own_server_user(self):
        # A key of one environment never logs in as the user of another (review 1, finding 6).
        environments = release.load_environments()
        for name, settings in environments.items():
            self.assertEqual(settings["ATONOTA_SSH_USER"], f"deploy-{name}")

    def test_environment_files_hold_no_secret(self):
        for path in sorted((DEPLOY / "environments").glob("*.env")):
            for key in release.parse_env_file(path):
                self.assertIsNone(release.SECRET_KEY.search(key), f"{path.name}: {key}")

    def test_unknown_key_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "alpha.env"
            path.write_text("ATONOTA_ENV=alpha\nATONOTA_DB_PASSWORD=x\n")
            with self.assertRaises(release.ReleaseError):
                release.parse_env_file(path)


class Manifest(unittest.TestCase):
    def test_valid_backend_manifest_passes_every_environment(self):
        manifest = backend_manifest()
        self.assertEqual(manifest["release_id"], f"backend-{COMMIT[:12]}-b7")
        for name in ("alpha", "beta", "rc", "prod"):
            release.check_manifest(manifest, name)

    def test_valid_web_manifest_passes(self):
        release.check_manifest(web_manifest(), "prod")

    def test_image_must_be_pinned_by_digest(self):
        manifest = backend_manifest()
        manifest["components"]["tenant"]["image"] = "ghcr.io/karacaismail/atonota-tenant:latest"
        with self.assertRaisesRegex(release.ReleaseError, "digest"):
            release.check_manifest(manifest, "alpha")

    def test_missing_component_is_allowed_before_rc_only(self):
        manifest = backend_manifest()
        del manifest["components"]["press"]
        release.check_manifest(manifest, "alpha")
        release.check_manifest(manifest, "beta")
        for name in ("rc", "prod"):
            with self.assertRaisesRegex(release.ReleaseError, "press"):
                release.check_manifest(manifest, name)

    def test_unknown_component_is_refused(self):
        manifest = backend_manifest()
        manifest["components"]["shell"] = {"image": image("shell")}
        with self.assertRaises(release.ReleaseError):
            release.check_manifest(manifest, "alpha")

    def test_release_id_must_match_commit_and_build(self):
        manifest = backend_manifest(release_id="backend-ffffffffffff-b7")
        with self.assertRaisesRegex(release.ReleaseError, "release_id"):
            release.check_manifest(manifest, "alpha")

    def test_build_must_be_a_positive_whole_number(self):
        # A build field like "1;touch${IFS}/tmp/pwned" once passed, because release_id was only
        # rebuilt from the same fields (review 1, finding 1).
        for build in ("1;touch${IFS}/tmp/pwned", "7", True, 0, -1, 7.0):
            manifest = backend_manifest(build=build)
            manifest["release_id"] = release.release_id("backend", COMMIT, build)
            with self.subTest(build=build), self.assertRaisesRegex(release.ReleaseError, "build"):
                release.check_manifest(manifest, "beta")

    def test_release_id_must_be_plain(self):
        manifest = backend_manifest(release_id=f"backend-{COMMIT[:12]}-b7 x")
        with self.assertRaises(release.ReleaseError):
            release.check_manifest(manifest, "alpha")

    def test_commit_must_be_full(self):
        with self.assertRaises(release.ReleaseError):
            release.new_manifest("backend", "abc123", 1, {})


class Promotion(unittest.TestCase):
    def record(self, manifest, environment="alpha", healthy=True):
        return {
            "environment": environment,
            "kind": manifest["kind"],
            "release_id": manifest["release_id"],
            "healthy": healthy,
        }

    def test_same_healthy_release_moves_one_step(self):
        manifest = backend_manifest()
        release.check_promotion(manifest, "beta", self.record(manifest))
        release.check_promotion(manifest, "rc", self.record(manifest, "beta"))
        release.check_promotion(manifest, "prod", self.record(manifest, "rc"))

    def test_alpha_is_never_a_promotion_target(self):
        manifest = backend_manifest()
        with self.assertRaises(release.ReleaseError):
            release.check_promotion(manifest, "alpha", self.record(manifest))

    def test_step_cannot_be_skipped(self):
        manifest = backend_manifest()
        with self.assertRaisesRegex(release.ReleaseError, "rc"):
            release.check_promotion(manifest, "prod", self.record(manifest, "beta"))

    def test_unhealthy_source_is_refused(self):
        manifest = backend_manifest()
        with self.assertRaisesRegex(release.ReleaseError, "health"):
            release.check_promotion(manifest, "beta", self.record(manifest, healthy=False))

    def test_other_release_in_source_is_refused(self):
        manifest = backend_manifest()
        record = self.record(manifest)
        record["release_id"] = f"backend-{COMMIT[:12]}-b6"
        with self.assertRaisesRegex(release.ReleaseError, "release"):
            release.check_promotion(manifest, "beta", record)

    def test_kind_must_match(self):
        manifest = backend_manifest()
        record = self.record(manifest)
        record["kind"] = "web"
        with self.assertRaises(release.ReleaseError):
            release.check_promotion(manifest, "beta", record)


class CommandLine(unittest.TestCase):
    def run_cli(self, *arguments):
        return subprocess.run(
            [sys.executable, "-I", str(DEPLOY / "release.py"), *arguments],
            capture_output=True,
            text=True,
        )

    def test_new_check_and_promote_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "release.json"
            created = self.run_cli(
                "new", "--kind", "backend", "--commit", COMMIT, "--build", "9", "--out", str(path),
                *(f"--image={name}={image(name)}" for name in release.REQUIRED["backend"]),
            )
            self.assertEqual(created.returncode, 0, created.stderr)
            self.assertEqual(self.run_cli("check", str(path), "--env", "prod").returncode, 0)
            record = Path(folder) / "alpha.json"
            made = self.run_cli("record", str(path), "--env", "alpha", "--out", str(record))
            self.assertEqual(made.returncode, 0, made.stderr)
            moved = self.run_cli("promote-check", str(path), "--target", "beta", "--source-record", str(record))
            self.assertEqual(moved.returncode, 0, moved.stderr)
            skipped = self.run_cli("promote-check", str(path), "--target", "rc", "--source-record", str(record))
            self.assertEqual(skipped.returncode, 1)
            self.assertIn("beta", skipped.stderr)

    def test_same_release_accepts_only_an_identical_manifest(self):
        # promote.Jenkinsfile compares the server copy with the copy Jenkins archived (finding 1).
        with tempfile.TemporaryDirectory() as folder:
            archived = Path(folder) / "archived.json"
            server = Path(folder) / "server.json"
            archived.write_text(json.dumps(backend_manifest(), indent=2))
            server.write_text(json.dumps(backend_manifest()))
            same = self.run_cli("same-release", str(archived), str(server))
            self.assertEqual(same.returncode, 0, same.stderr)
            changed = backend_manifest()
            changed["components"]["tenant"]["image"] = image("tenant").replace("a" * 64, "c" * 64)
            server.write_text(json.dumps(changed))
            other = self.run_cli("same-release", str(archived), str(server))
            self.assertEqual(other.returncode, 1)
            self.assertIn("differs", other.stderr)

    def test_field_prints_one_value(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "release.json"
            path.write_text(json.dumps(backend_manifest()))
            printed = self.run_cli("field", str(path), "release_id")
            self.assertEqual(printed.stdout.strip(), f"backend-{COMMIT[:12]}-b7")


class DeployFiles(unittest.TestCase):
    """The release carries the compose files and scripts of its own commit (review 2, Ö8)."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.folder)
        release.write_json(backend_manifest(), self.folder / "release.json")

    def test_pack_then_check_passes(self):
        release.pack_deploy(DEPLOY, self.folder, COMMIT)
        listed = release.read_json(self.folder / "deploy" / "files.json")["files"]
        for name in ("compose/stack.yaml", "compose/Caddyfile", "remote/apply", "environments/prod.env"):
            self.assertIn(name, listed)
        self.assertFalse(any(name.startswith("tests/") for name in listed))
        self.assertTrue((self.folder / "deploy" / "remote" / "apply").stat().st_mode & 0o100)
        release.check_deploy(self.folder)

    def test_extra_file_is_refused(self):
        release.pack_deploy(DEPLOY, self.folder, COMMIT)
        (self.folder / "deploy" / "remote" / "extra").write_text("echo\n")
        with self.assertRaisesRegex(release.ReleaseError, "extra"):
            release.check_deploy(self.folder)

    def test_missing_file_is_refused(self):
        release.pack_deploy(DEPLOY, self.folder, COMMIT)
        (self.folder / "deploy" / "compose" / "edge.yaml").unlink()
        with self.assertRaisesRegex(release.ReleaseError, "edge.yaml"):
            release.check_deploy(self.folder)

    def test_list_without_a_needed_file_is_refused(self):
        release.pack_deploy(DEPLOY, self.folder, COMMIT)
        listing = release.read_json(self.folder / "deploy" / "files.json")
        del listing["files"]["remote/rollback"]
        (self.folder / "deploy" / "remote" / "rollback").unlink()
        release.write_json(listing, self.folder / "deploy" / "files.json")
        with self.assertRaisesRegex(release.ReleaseError, "remote/rollback"):
            release.check_deploy(self.folder)


if __name__ == "__main__":
    unittest.main()
