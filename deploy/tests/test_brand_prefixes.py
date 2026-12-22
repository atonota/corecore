# SPDX-License-Identifier: MIT
"""The six address prefixes are brand settings (decision 0024, section 3.1, AJA-4623).

The tests use the example brand in examples/brand/brand.env. Its prefixes differ from the
defaults, so a prefix written in code makes a test fail. No test here writes a default.
"""

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
BACKEND = DEPLOY.parent
sys.path.insert(0, str(DEPLOY))

import brand  # noqa: E402
import release  # noqa: E402

EXAMPLE = BACKEND / "examples" / "brand" / "brand.env"
PREFIX_KEYS = (
    "IDENTITY_LOGIN_PREFIX",
    "IDENTITY_API_PREFIX",
    "PLATFORM_PRESS_PREFIX",
    "PLATFORM_TENANT_PREFIX",
    "PLATFORM_SAMPLE_TENANT",
    "PLATFORM_CI_PREFIX",
)
REQUIRED = "PRODUCT_NAME=Example\nBRAND_DOMAIN=x.test\nIDENTITY_DOMAIN=id.test\n"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class PrefixSettings(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.file = Path(self.temp.name) / "brand.env"

    def load(self, text):
        self.file.write_text(text, encoding="utf-8")
        return brand.load_brand(self.file)

    def test_the_reader_names_the_six_prefix_settings(self):
        self.assertEqual(tuple(brand.PREFIX_DEFAULTS), PREFIX_KEYS)
        self.assertEqual(set(brand.KEYS), set(brand.REQUIRED_KEYS) | set(PREFIX_KEYS))

    def test_a_missing_prefix_gets_the_reader_default(self):
        values = self.load(REQUIRED)
        for key in PREFIX_KEYS:
            self.assertEqual(values[key], brand.PREFIX_DEFAULTS[key], key)

    def test_the_example_brand_sets_every_prefix_away_from_the_default(self):
        values = brand.load_brand(EXAMPLE)
        for key in PREFIX_KEYS:
            self.assertNotEqual(values[key], brand.PREFIX_DEFAULTS[key], key)

    def test_a_prefix_is_one_nonempty_dns_label(self):
        # Rule 2. A dot, an empty value, a scheme or a bad label is refused.
        for prefix in ("", "sign.in", "-x", "x-", "x_y", "https://x", "a" * 64, "ç"):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                self.load(REQUIRED + f"IDENTITY_LOGIN_PREFIX={prefix}\n")

    def test_a_prefix_is_not_an_environment_name(self):
        # Rule 3. alpha.<domain> is already the base of an environment.
        for key in PREFIX_KEYS:
            for name in release.ORDER:
                with self.subTest(key=key, name=name), self.assertRaises(ValueError):
                    self.load(REQUIRED + f"{key}={name.upper()}\n")

    def test_a_platform_domain_under_the_identity_domain_is_refused(self):
        # Rule 4: the platform base host would equal a sign-in name, e.g. signin.<IDENTITY_DOMAIN>.
        with self.assertRaises(ValueError):
            self.load("PRODUCT_NAME=Example\nBRAND_DOMAIN=signin.id.test\nIDENTITY_DOMAIN=id.test\n")

    def test_a_prefix_is_set_once(self):
        with self.assertRaises(ValueError):
            self.load(REQUIRED + "PLATFORM_CI_PREFIX=build\nPLATFORM_CI_PREFIX=make\n")


class GeneratedAddresses(unittest.TestCase):
    """Rule 4 and 5: release.py joins the addresses, and every address is unique."""

    def brand(self, **changes):
        values = brand.load_brand(EXAMPLE)
        values.update(changes)
        return values

    def test_the_hosts_use_the_example_prefixes(self):
        values = self.brand()
        hosts = release.host_names("beta", values)
        identity = "beta." + values["IDENTITY_DOMAIN"]
        platform = "beta." + values["BRAND_DOMAIN"]
        self.assertEqual(hosts["ATONOTA_ID_HOST"], f"{values['IDENTITY_LOGIN_PREFIX']}.{identity}")
        self.assertEqual(hosts["ATONOTA_ID_API_HOST"], f"{values['IDENTITY_API_PREFIX']}.{identity}")
        self.assertEqual(hosts["ATONOTA_PRESS_HOST"], f"{values['PLATFORM_PRESS_PREFIX']}.{platform}")
        zone = f"{values['PLATFORM_TENANT_PREFIX']}.{platform}"
        self.assertEqual(hosts["ATONOTA_TENANT_ZONE"], zone)
        self.assertEqual(hosts["ATONOTA_TENANT_SITES"], f"{values['PLATFORM_SAMPLE_TENANT']}.{zone}")

    def test_the_ci_host_uses_the_ci_prefix(self):
        values = self.brand()
        self.assertEqual(release.ci_host(values), f"{values['PLATFORM_CI_PREFIX']}.{values['BRAND_DOMAIN']}")

    def test_no_default_prefix_reaches_the_example_output(self):
        values = self.brand()
        labels = set()
        for label in ("alpha", ""):
            for host in release.host_names(label, values).values():
                labels.update(host.split("."))
        labels.update(release.ci_host(values).split("."))
        self.assertEqual(labels & set(brand.PREFIX_DEFAULTS.values()), set())

    def test_two_equal_addresses_are_refused(self):
        cases = (
            {"IDENTITY_API_PREFIX": "signin"},
            {"PLATFORM_TENANT_PREFIX": "manage"},
            {"PLATFORM_CI_PREFIX": "manage"},
        )
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(release.ReleaseError):
                release.host_names("", self.brand(**changes))

    def test_equal_domains_need_distinct_prefixes_across_products(self):
        values = self.brand(IDENTITY_DOMAIN=self.brand()["BRAND_DOMAIN"])
        release.host_names("", values)
        with self.assertRaises(release.ReleaseError):
            release.host_names("", dict(values, PLATFORM_PRESS_PREFIX=values["IDENTITY_LOGIN_PREFIX"]))

    def test_environments_follow_the_example_brand(self):
        values = brand.load_brand(EXAMPLE)
        environments = release.load_environments(brand_file=EXAMPLE)
        for name, settings in environments.items():
            with self.subTest(environment=name):
                self.assertTrue(settings["ATONOTA_ID_HOST"].startswith(values["IDENTITY_LOGIN_PREFIX"] + "."))
                self.assertTrue(settings["ATONOTA_TENANT_SITES"].startswith(values["PLATFORM_SAMPLE_TENANT"] + "."))

    def test_a_prefixed_name_equal_to_a_base_host_is_refused(self):
        values = self.brand()
        with self.assertRaises(release.ReleaseError):
            release.host_names("", dict(values, BRAND_DOMAIN=f"{values['IDENTITY_LOGIN_PREFIX']}.other.test",
                                        IDENTITY_DOMAIN="other.test"))

    def test_only_release_joins_the_prefixed_addresses(self):
        # Rule 5. Other code reads a ready address. A default prefix joined to a dot in code
        # outside the reader and release.py means a second place that builds addresses.
        defaults = brand.PREFIX_DEFAULTS.values()
        for path in (BACKEND / "identity" / "atonota_login" / "atonota_login" / "platforms.py",
                     DEPLOY / "release.py", DEPLOY / "parity" / "parity.py"):
            text = path.read_text(encoding="utf-8")
            for prefix in defaults:
                for form in (f'"{prefix}.', f"'{prefix}.", f'f"{prefix}.'):
                    with self.subTest(file=path.name, form=form):
                        self.assertNotIn(form, text)


class LoginPlatforms(unittest.TestCase):
    """Rule 6: platforms.py takes the login prefix from the environment settings."""

    @classmethod
    def setUpClass(cls):
        product = BACKEND / "identity" / "atonota_login"
        sys.path.insert(0, str(product))
        cls.platforms = load_module("brand_prefix_platforms", product / "atonota_login" / "platforms.py")

    def test_the_login_host_follows_the_setting(self):
        environment = {
            "ATONOTA_ID_BASE_HOST": "beta.id.test",
            "ATONOTA_ID_HOST": "signin.beta.id.test",
            "IDENTITY_LOGIN_PREFIX": "signin",
        }
        self.assertEqual(self.platforms.login_host(environment), "signin.beta.id.test")

    def test_a_host_with_another_prefix_is_refused(self):
        environment = {
            "ATONOTA_ID_BASE_HOST": "beta.id.test",
            "ATONOTA_ID_HOST": "other.beta.id.test",
            "IDENTITY_LOGIN_PREFIX": "signin",
        }
        with self.assertRaises(self.platforms.RegistryError):
            self.platforms.login_host(environment)

    def test_a_missing_setting_is_refused(self):
        environment = {"ATONOTA_ID_BASE_HOST": "beta.id.test", "ATONOTA_ID_HOST": "x.beta.id.test"}
        with self.assertRaises(self.platforms.RegistryError):
            self.platforms.login_host(environment)


class SharedExample(unittest.TestCase):
    """Rule 7: every reader of brand.env accepts the same keys from one example file."""

    def test_the_python_readers_agree_on_the_example(self):
        expected = brand.load_brand(EXAMPLE)
        self.assertEqual(set(expected), set(brand.KEYS))
        values = load_module(
            "brand_prefix_values", BACKEND / "identity" / "atonota_login" / "tests" / "brand_values.py"
        )
        self.assertEqual(values.read_brand(EXAMPLE), expected)
        hardcode = load_module("brand_prefix_hardcode", DEPLOY / "tests" / "test_brand_hardcode.py")
        self.assertEqual(hardcode.read_brand(EXAMPLE), expected)

    def run_dev_script(self, brand_text):
        bash = shutil.which("bash")
        self.assertIsNotNone(bash, "bash is needed to run kc-dev.sh")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            keycloak = root / "backend" / "identity" / "keycloak"
            (keycloak / "bin").mkdir(parents=True)
            shutil.copy2(BACKEND / "identity" / "keycloak" / "bin" / "kc-dev.sh", keycloak / "bin")
            (keycloak / ".env.example").write_text("", encoding="utf-8")
            (root / "backend" / "brand.env").write_text(brand_text, encoding="utf-8")
            stand_ins = root / "stand-ins"
            stand_ins.mkdir()
            docker = stand_ins / "docker"
            docker.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            docker.chmod(0o755)
            env = {
                "PATH": f"{stand_ins}:/usr/bin:/bin",
                "HOME": folder,
                "PANE_PORT": "5990",
                "KC_ENV_FILE": str(root / "test.env"),
                "COMPOSE_PROJECT_NAME": "fs-brand-prefix-test",
            }
            completed = subprocess.run(
                [bash, str(keycloak / "bin" / "kc-dev.sh"), "config"],
                env=env, capture_output=True, text=True, timeout=60,
            )
            return completed

    def test_the_dev_script_accepts_the_example(self):
        completed = self.run_dev_script(EXAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_the_dev_script_accepts_what_the_reader_accepts(self):
        for line in ("IDENTITY_LOGIN_PREFIX= signin ", " PLATFORM_CI_PREFIX=Build"):
            with self.subTest(line=line):
                path = Path(tempfile.mkdtemp()) / "brand.env"
                self.addCleanup(shutil.rmtree, path.parent)
                path.write_text(REQUIRED + line + "\n", encoding="utf-8")
                brand.load_brand(path)
                completed = self.run_dev_script(REQUIRED + line + "\n")
                self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_the_dev_script_refuses_what_the_reader_refuses(self):
        for line in ("IDENTITY_LOGIN_PREFIX=beta", "IDENTITY_LOGIN_PREFIX=sign.in", "IDENTITY_LOGIN_PREFIX=",
                     "UNKNOWN_PREFIX=x", "IDENTITY_LOGIN_PREFIX=girş", "PLATFORM_CI_PREFIX=a\nPLATFORM_CI_PREFIX=b"):
            with self.subTest(line=line):
                completed = self.run_dev_script(REQUIRED + line + "\n")
                self.assertEqual(completed.returncode, 2, completed.stderr)
                path = Path(tempfile.mkdtemp()) / "brand.env"
                self.addCleanup(shutil.rmtree, path.parent)
                path.write_text(REQUIRED + line + "\n", encoding="utf-8")
                with self.assertRaises(ValueError):
                    brand.load_brand(path)


if __name__ == "__main__":
    os.chdir(BACKEND)
    unittest.main()
