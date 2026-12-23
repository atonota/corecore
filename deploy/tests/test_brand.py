"""Brand contract: AJA-1059 plan, one setting and release-owned environment output."""

import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

DEPLOY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEPLOY))

import release  # noqa: E402

# A full path to bash keeps the calls free of a PATH lookup (Bandit B607).
# Without bash the tests cannot read the shell files, so they stop with a clear error.
BASH = shutil.which("bash")


class BrandDeployment(unittest.TestCase):
    def setUp(self):
        if not BASH:
            self.fail("bash was not found on PATH; these tests need bash to read the shell files.")
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "backend" / "deploy"
        shutil.copytree(
            DEPLOY, self.source, ignore=shutil.ignore_patterns("__pycache__", "tests")
        )
        self.brand_file = self.source.parent / "brand.env"
        self.write_brand("Example Login", "example.test")

    def write_brand(self, product, domain, identity="example-id.test"):
        self.brand_file.write_text(
            f"PRODUCT_NAME={product}\nBRAND_DOMAIN={domain}\nIDENTITY_DOMAIN={identity}\n",
            encoding="utf-8",
        )

    def pack(self, name):
        folder = self.root / name
        release.pack_deploy(self.source, folder, "a" * 40)
        return folder / "deploy"

    def read_host(self, packed, env):
        result = subprocess.run(
            [
                BASH,
                "-c",
                '. "$1"; load_host_env "$2"; python3 -c '
                "'import os,json; print(json.dumps(dict(os.environ)))'",
                "brand-test",
                str(packed / "remote" / "common.sh"),
                str(packed / "environments" / f"{env}.env"),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(result.stdout)

    def test_brand_changes_every_environment_in_new_release_only(self):
        first = self.pack("first")
        self.write_brand("Second Login", "second.test", "second-id.test")
        second = self.pack("second")
        for packed, domain, identity, product in (
            (first, "example.test", "example-id.test", "Example Login"),
            (second, "second.test", "second-id.test", "Second Login"),
        ):
            for env in ("alpha", "beta", "rc", "prod"):
                with self.subTest(release=packed.parent.name, env=env):
                    actual = self.read_host(packed, env)
                    base = domain if env == "prod" else f"{env}.{domain}"
                    id_base = identity if env == "prod" else f"{env}.{identity}"
                    self.assertEqual(actual["ATONOTA_BASE_HOST"], base)
                    self.assertEqual(actual["ATONOTA_ID_BASE_HOST"], id_base)
                    self.assertEqual(actual["ATONOTA_ID_HOST"], f"login.{id_base}")
                    self.assertEqual(actual["ATONOTA_ID_API_HOST"], f"api.{id_base}")
                    self.assertEqual(actual["ATONOTA_PRESS_HOST"], f"press.{base}")
                    self.assertEqual(actual["ATONOTA_TENANT_ZONE"], f"app.{base}")
                    self.assertEqual(actual["ATONOTA_TENANT_SITES"], f"demo.app.{base}")
                    self.assertEqual(actual["PRODUCT_NAME"], product)

    def test_display_name_is_data_in_both_shell_readers(self):
        marker = self.root / "executed"
        product = f"Example's Login $UNSET `touch {marker}` $(touch {marker}) # title\\"
        self.write_brand(product, "example.test")
        packed = self.pack("quoted")
        self.assertEqual(self.read_host(packed, "alpha")["PRODUCT_NAME"], product)
        result = subprocess.run(
            [
                BASH,
                "-c",
                '. "$1"; load_env alpha; printf "%s" "$PRODUCT_NAME"',
                "brand-test",
                str(self.source / "bin" / "lib.sh"),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, product)
        self.assertFalse(marker.exists())

    def test_real_product_name_reaches_every_environment_unchanged(self):
        # AJA-4316: the real name is lower case and holds a space.
        product = release.load_brand()["PRODUCT_NAME"]
        self.write_brand(product, "example.test")
        packed = self.pack("real-name")
        for env in ("alpha", "beta", "rc", "prod"):
            with self.subTest(env=env):
                self.assertEqual(self.read_host(packed, env)["PRODUCT_NAME"], product)

    @unittest.skipUnless(shutil.which("docker"), "Docker Compose CLI is not installed")
    def test_compose_reads_display_name_without_interpolation(self):
        product = "Örnek's Login $UNSET ${UNSET} # title\\"
        self.write_brand(product, "example.test")
        packed = self.pack("compose")
        compose = self.root / "compose.yaml"
        compose.write_text(
            "services:\n  test:\n    image: example.invalid/test\n"
            "    environment:\n      NAME: ${PRODUCT_NAME:?}\n"
        )
        command = ["docker"]
        if sys.platform == "darwin":
            command += ["--context", "colima-factory"]
        result = subprocess.run(
            command
            + [
                "compose",
                "--env-file",
                str(packed / "environments/alpha.env"),
                "-f",
                str(compose),
                "config",
                "--environment",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"PRODUCT_NAME={product}", result.stdout.splitlines())

    def test_reader_rejects_incomplete_ambiguous_or_unsafe_settings(self):
        load_brand = importlib.import_module("brand").load_brand
        ok = "PRODUCT_NAME=Example\nBRAND_DOMAIN=x.test\n"
        for content in (
            "PRODUCT_NAME=Example\n",
            "PRODUCT_NAME=Example\nIDENTITY_DOMAIN=id.test\n",
            ok,
            ok + "IDENTITY_DOMAIN=id.test\nEXTRA=x\n",
            "PRODUCT_NAME=Example\nPRODUCT_NAME=Other\nBRAND_DOMAIN=x.test\nIDENTITY_DOMAIN=id.test\n",
            "PRODUCT_NAME=\nBRAND_DOMAIN=x.test\nIDENTITY_DOMAIN=id.test\n",
            "PRODUCT_NAME=Example\nBRAND_DOMAIN=https://x.test/path\nIDENTITY_DOMAIN=id.test\n",
            "PRODUCT_NAME=Example\nBRAND_DOMAIN=$(touch x)\nIDENTITY_DOMAIN=id.test\n",
            "PRODUCT_NAME=Example\nBRAND_DOMAIN=-bad.test\nIDENTITY_DOMAIN=id.test\n",
            "PRODUCT_NAME=Example\nBRAND_DOMAIN=x..test\nIDENTITY_DOMAIN=id.test\n",
            # IDENTITY_DOMAIN passes the same root DNS name check as BRAND_DOMAIN (AJA-4396).
            ok + "IDENTITY_DOMAIN=\n",
            ok + "IDENTITY_DOMAIN=https://id.test\n",
            ok + "IDENTITY_DOMAIN=id.test:8443\n",
            ok + "IDENTITY_DOMAIN=id.test/path\n",
            ok + "IDENTITY_DOMAIN=localhost\n",
            ok + "IDENTITY_DOMAIN=-bad.test\n",
            ok + "IDENTITY_DOMAIN=$(touch x)\n",
            # A name under BRAND_DOMAIN collides with the environment names, e.g. alpha.<BRAND_DOMAIN>.
            ok + "IDENTITY_DOMAIN=alpha.x.test\n",
            ok + "IDENTITY_DOMAIN=login.X.TEST\n",
        ):
            with self.subTest(content=content):
                self.brand_file.write_text(content)
                with self.assertRaises(ValueError):
                    load_brand(self.brand_file)

    def test_reader_preserves_spaces_and_unicode(self):
        self.write_brand("Örnek Giriş", "example.test")
        self.assertEqual(
            importlib.import_module("brand").load_brand(self.brand_file),
            {
                "PRODUCT_NAME": "Örnek Giriş",
                "BRAND_DOMAIN": "example.test",
                "IDENTITY_DOMAIN": "example-id.test",
            },
        )

    def test_identity_domain_may_equal_the_brand_domain(self):
        # AJA-4396, section 3.7: the same name is allowed, a name under BRAND_DOMAIN is not.
        self.write_brand("Example Login", "example.test", "example.test")
        values = importlib.import_module("brand").load_brand(self.brand_file)
        self.assertEqual(values["IDENTITY_DOMAIN"], "example.test")
        self.write_brand("Example Login", "example.test", "notexample.test")
        values = importlib.import_module("brand").load_brand(self.brand_file)
        self.assertEqual(values["IDENTITY_DOMAIN"], "notexample.test")

    def test_checkout_brand_file_names_the_identity_domain(self):
        # The value lives only in brand.env; the test reads it and never writes it (AJA-1053).
        values = importlib.import_module("brand").load_brand()
        self.assertEqual(set(values), {"PRODUCT_NAME", "BRAND_DOMAIN", "IDENTITY_DOMAIN"})

    def test_missing_identity_domain_stops_before_release_output(self):
        self.brand_file.write_text(
            "PRODUCT_NAME=Example Login\nBRAND_DOMAIN=example.test\n", encoding="utf-8"
        )
        with self.assertRaises(ValueError):
            self.pack("no-identity")
        self.assertFalse((self.root / "no-identity" / "deploy").exists())

    def test_missing_brand_stops_before_release_output(self):
        self.brand_file.unlink()
        with self.assertRaises((ValueError, OSError)):
            self.pack("missing")
        self.assertFalse((self.root / "missing" / "deploy").exists())

    def test_pack_supplies_brand_to_keycloak_and_site_contract(self):
        packed = self.pack("contract")
        self.assertIn(
            "IDENTITY_BRAND_NAME: ${PRODUCT_NAME:?",
            (packed / "compose/stack.yaml").read_text(),
        )
        keycloak = (packed / "settings/keycloak.production.env.example").read_text()
        self.assertNotIn("\nIDENTITY_BRAND_NAME=", keycloak)
        tenant = (packed / "settings/tenant-site.production.env.example").read_text()
        self.assertIn("identity_brand_name=Example Login", tenant)

    def test_site_brand_conflict_stops_but_missing_value_can_be_written(self):
        sys.path.insert(0, str(DEPLOY / "remote"))
        settings = importlib.import_module("settings")
        packed = self.pack("site-check")
        lists = packed / "settings"
        required = [
            entry.key
            for entry in settings.parse_list(
                lists / "tenant-site.production.env.example"
            )
            if not entry.optional
        ]
        site = "demo.app.alpha.example.test"
        probe = {site: {"set": required, "differs": []}}
        self.assertEqual(settings.check_sites(lists, probe, [site], "alpha"), [])
        probe[site]["set"].append("identity_brand_name")
        probe[site]["differs"].append("identity_brand_name")
        self.assertTrue(
            any(
                "identity_brand_name" in problem
                for problem in settings.check_sites(lists, probe, [site], "alpha")
            )
        )

    def test_duplicate_keycloak_brand_in_server_file_is_rejected(self):
        import test_settings

        packed = self.pack("keycloak-check")
        etc = self.root / "etc"
        test_settings.fill_server(etc, "alpha")
        settings = test_settings.settings
        issues = settings.check_files("alpha", packed / "settings", etc)
        self.assertTrue(
            any("remove IDENTITY_BRAND_NAME" in problem for problem in issues)
        )

    def test_deployment_scope_has_no_hardcoded_brand(self):
        import test_brand_hardcode as scanner

        root, files = scanner.tracked_files()
        files = [
            name
            for name in files
            if name.startswith("deploy/")
            or name == "dev/Dockerfile.tenant"
        ]
        self.assertEqual(
            scanner.find_hits(
                root,
                files,
                scanner.read_brand(scanner.BRAND_ENV),
                scanner.read_exclusions(scanner.EXCLUSIONS),
            ),
            [],
        )

    def test_offsite_settings_still_load_without_executing_values(self):
        settings_file = self.root / "offsite.env"
        settings_file.write_text(
            "RCLONE_CONFIG_OFFSITE_TYPE=s3\n"
            "RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY='fake-$UNSET'\n"
        )
        result = subprocess.run(
            [
                BASH,
                "-c",
                '. "$1"; load_host_env "$2"; printf "%s" "$RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY"',
                "brand-test",
                str(self.source / "remote/common.sh"),
                str(settings_file),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "fake-$UNSET")

    def test_health_uses_running_release_hosts_after_checkout_brand_changes(self):
        packed = self.pack("health")
        self.write_brand("Second Login", "second.test", "second-id.test")
        fake = self.root / "fake-bin"
        fake.mkdir()
        script = """#!/usr/bin/env python3
import json,os,pathlib,sys
name=pathlib.Path(sys.argv[0]).name
if name == "ssh":
    print("main.js" if sys.argv[-1].endswith("web-asset") else os.environ["FAKE_RELEASE_ID"])
elif name == "scp" and sys.argv[-2].endswith("/host.env"):
    pathlib.Path(sys.argv[-1]).write_text(pathlib.Path(os.environ["FAKE_HOST_ENV"]).read_text())
elif name == "curl":
    url=sys.argv[-1]
    with open(os.environ["FAKE_URL_LOG"],"a") as log: log.write(url+"\\n")
    if "openid-configuration" in url: print(json.dumps({"issuer":os.environ.get("FAKE_ISSUER") or url.split("/.well-known")[0]},separators=(",",":")))
    elif url.endswith("/admin/") or "://api." in url: print("404")
    elif url.endswith("/panel"): print(os.environ.get("FAKE_PANEL_RESULT") or "302 /login")
    elif url.endswith("/api/method/ping") and not url.startswith("https://press."):
        print(os.environ.get("FAKE_GUEST_RESULT") or "404 0")
    else: print('{"message":"pong"}')
"""
        for name in ("ssh", "scp", "curl"):
            path = fake / name
            path.write_text(script)
            path.chmod(0o755)
        for kind in ("backend", "web"):
            with self.subTest(kind=kind):
                components = (
                    {
                        name: {"image": "example.invalid/test@sha256:" + "b" * 64}
                        for name in release.REQUIRED["backend"]
                    }
                    if kind == "backend"
                    else {
                        "panel": {
                            "file": "atonota-web-aaaaaaaaaaaa.tar.gz",
                            "sha256": "c" * 64,
                        }
                    }
                )
                manifest = release.new_manifest(kind, "a" * 40, 1, components)
                # Resume also supplies only the manifest, without a local deploy archive.
                folder = self.root / f"health-{kind}"
                folder.mkdir()
                (folder / "release.json").write_text(json.dumps(manifest))
                if kind == "web":
                    shutil.copytree(packed, folder / "deploy")
                log = self.root / f"urls-{kind}"
                result = subprocess.run(
                    [str(self.source / "bin/health"), "alpha", str(folder)],
                    env={
                        **os.environ,
                        "PATH": f"{fake}:{os.environ['PATH']}",
                        "FAKE_RELEASE_ID": manifest["release_id"],
                        "FAKE_URL_LOG": str(log),
                        "FAKE_HOST_ENV": str(packed / "environments/alpha.env"),
                    },
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                urls = log.read_text().splitlines()
                self.assertTrue(urls)
                self.assertTrue(
                    all(
                        ".alpha.example.test/" in url
                        or ".alpha.example-id.test/" in url
                        for url in urls
                    ),
                    urls,
                )
                if kind == "backend":
                    # The issuer of the discovery document is the login host (AJA-4396).
                    self.assertIn(
                        "https://login.alpha.example-id.test/realms/platform/.well-known/openid-configuration",
                        urls,
                    )
                    self.assertIn("https://api.alpha.example-id.test/", urls)
                    self.assertIn(
                        "pass https://login.alpha.example-id.test/realms/platform/.well-known/openid-configuration",
                        result.stdout,
                    )
                    self.assertIn("pass identity gateway closed", result.stdout)
                    self.assertIn(
                        "pass https://demo.app.alpha.example.test/api/method/ping",
                        result.stdout,
                    )
                    self.assertIn(
                        "pass https://demo.app.alpha.example.test/panel",
                        result.stdout,
                    )
            if kind != "backend":
                continue
            for overrides, error in (
                ({"FAKE_ISSUER": "https://login.alpha.example.test/realms/platform"}, "issuer"),
                ({"FAKE_GUEST_RESULT": '{"message":"pong"}'}, "empty 404"),
                ({"FAKE_GUEST_RESULT": "404 1"}, "empty 404"),
                ({"FAKE_GUEST_RESULT": "502 0"}, "empty 404"),
                ({"FAKE_PANEL_RESULT": "200 "}, "expected 302 to /login"),
            ):
                with self.subTest(overrides=overrides), patch.dict(os.environ, overrides):
                    wrong = subprocess.run(
                        [str(self.source / "bin/health"), "alpha", str(folder)],
                        env={
                            **os.environ,
                            "PATH": f"{fake}:{os.environ['PATH']}",
                            "FAKE_RELEASE_ID": manifest["release_id"],
                            "FAKE_URL_LOG": str(log),
                            "FAKE_HOST_ENV": str(packed / "environments/alpha.env"),
                        },
                        capture_output=True,
                        text=True,
                    )
                    self.assertNotEqual(wrong.returncode, 0, wrong.stdout)
                    self.assertIn(error, wrong.stderr)


if __name__ == "__main__":
    unittest.main()
