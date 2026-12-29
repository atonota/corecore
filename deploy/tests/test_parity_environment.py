"""File checks for the live-like local environment (deploy/parity, AJA-6574).

The environment runs compose/stack.yaml with one override file. These tests read files only;
the checks against the running environment are in deploy/parity/tests/test_live.py.
Decision: the five conditions of the "karar" document of AJA-6558.
"""

import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

DEPLOY = Path(__file__).resolve().parents[1]
BACKEND = DEPLOY.parent
PARITY = DEPLOY / "parity"
# Other tests list deploy/remote file by file; a bytecode folder there would break them.
sys.dont_write_bytecode = True
sys.path.insert(0, str(DEPLOY / "remote"))
sys.path.insert(0, str(PARITY))

import settings  # noqa: E402

DIGEST = r"sha256:[0-9a-f]{64}"


def read(path):
    return Path(path).read_text(encoding="utf-8")


def service_blocks(text):
    """Map each service of a compose file to the text of its block (two-space indent)."""
    body = re.search(r"(?ms)^services:\n(.*?)(?=^\S|\Z)", text).group(1)
    blocks = {}
    for match in re.finditer(r"(?ms)^  ([a-z][a-z0-9-]*):(?: &[-a-z]+)?\n(.*?)(?=^  [a-z#]|\Z)", body):
        blocks[match.group(1)] = match.group(2)
    return blocks


def load_parity():
    import parity

    return parity


class PinTest(unittest.TestCase):
    """Condition 1 and 2: the image and the versions are written in the repository."""

    def setUp(self):
        self.pins = settings.parse_env(PARITY / "release.env")

    def test_tenant_image_is_pinned_by_digest(self):
        self.assertRegex(self.pins["ATONOTA_IMAGE_TENANT"], rf"^{DIGEST}$")

    def test_base_image_is_the_base_of_the_production_image(self):
        base = re.search(r"(?m)^FROM (\S+)", read(DEPLOY / "images/tenant.Dockerfile")).group(1)
        self.assertRegex(base, rf"@{DIGEST}$")
        self.assertEqual(self.pins["PARITY_BASE_IMAGE"], base)

    def test_press_version_is_the_version_of_the_production_image(self):
        press = read(DEPLOY / "images/press.Dockerfile")
        self.assertEqual(self.pins["PARITY_PRESS_TAG"], re.search(r"ARG PRESS_TAG=(\S+)", press).group(1))
        self.assertEqual(self.pins["PARITY_PRESS_COMMIT"], re.search(r"ARG PRESS_COMMIT=(\S+)", press).group(1))
        # Both production images start from one base, so one Frappe version serves both.
        bases = set(re.findall(r"(?m)^FROM (\S+)", press))
        self.assertEqual(bases, {self.pins["PARITY_BASE_IMAGE"]})

    def test_framework_versions_are_recorded(self):
        for key in ("PARITY_FRAPPE_VERSION", "PARITY_ERPNEXT_VERSION"):
            self.assertRegex(self.pins[key], r"^16\.\d+\.\d+$")
        tenant = read(DEPLOY / "images/tenant.Dockerfile")
        self.assertNotIn("PARITY_HRMS_TAG", self.pins)
        self.assertNotIn("hrms", tenant.lower())

    def test_press_follows_the_alpha_setting(self):
        alpha = settings.parse_env(DEPLOY / "environments/alpha.env")
        self.assertEqual(self.pins["ATONOTA_PRESS_ENABLED"], alpha["ATONOTA_PRESS_ENABLED"])


class ComposeTest(unittest.TestCase):
    """The override keeps the services of stack.yaml as they run on a server."""

    def setUp(self):
        self.stack = service_blocks(read(DEPLOY / "compose/stack.yaml"))
        self.override = service_blocks(read(PARITY / "compose.yaml"))

    def test_override_changes_no_image_and_no_command_of_the_stack(self):
        for name in self.stack.keys() & self.override.keys():
            self.assertNotRegex(self.override[name], r"(?m)^    (image|command|entrypoint|healthcheck):", name)

    def test_started_services_exist_in_the_stack(self):
        parity = load_parity()
        self.assertLessEqual(set(parity.STACK_SERVICES), self.stack.keys())
        for name in ("tenant-web", "tenant-socket", "tenant-worker", "tenant-worker-long", "tenant-frontend", "tenant-db"):
            self.assertIn(name, parity.STACK_SERVICES)

    def test_edge_uses_the_image_of_the_production_edge(self):
        edge = re.search(r"(?m)^    image: (\S+)", read(DEPLOY / "compose/edge.yaml")).group(1)
        self.assertRegex(edge, rf"@{DIGEST}$")
        self.assertIn(f"    image: {edge}\n", self.override["caddy"])

    def test_mail_catcher_is_pinned_and_stays_inside(self):
        block = self.override["mailpit"]
        self.assertRegex(block, rf"(?m)^    image: axllent/mailpit:v[\d.]+@{DIGEST}$")
        self.assertNotRegex(block, r"(?m)^    ports:")

    def test_new_services_carry_every_image_by_digest(self):
        for name in self.override.keys() - self.stack.keys():
            for image in re.findall(r"(?m)^    image: (\S+)", self.override[name]):
                self.assertRegex(image, rf"@{DIGEST}$", name)

    def test_published_ports_bind_only_the_loopback_address(self):
        ports = re.findall(r"(?m)^\s+- \"?([^\s\"]*:\d+(?:/udp)?)\"?$", read(PARITY / "compose.yaml"))
        self.assertTrue(ports)
        for port in ports:
            self.assertTrue(port.startswith("127.0.0.1:"), port)
        self.assertNotRegex(read(PARITY / "compose.yaml"), r"(?m)^\s+network_mode:")

    def test_compose_uses_the_actual_edge_network(self):
        parity = load_parity()
        with patch.object(parity, "docker") as docker:
            docker.return_value.stdout = "172.29.42.0/24 "
            parity.compose("up", "tenant-frontend")
            self.assertEqual(docker.call_args_list[0].args[-1], f"atonota-edge-{parity.ENV}")
            self.assertEqual(docker.call_args.kwargs["environment"]["ATONOTA_EDGE_SUBNET"], "172.29.42.0/24")
            docker.reset_mock()
            docker.return_value.stdout = ""
            with self.assertRaises(settings.SettingsError):
                parity.compose("up", "tenant-frontend")
            docker.assert_called_once()

    def test_compose_accepts_the_two_files(self):
        parity = load_parity()
        try:
            subprocess.run(["docker", "compose", "version"], check=True, capture_output=True)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("docker compose is not installed")
        environment = parity.compose_environment({"tenant": "/dev/null", "tenant-db": "/dev/null"})
        listed = subprocess.run(
            ["docker", "compose", *parity.compose_files(), "config", "--services"],
            env=environment, capture_output=True, text=True)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        services = set(listed.stdout.split())
        self.assertLessEqual(set(parity.STACK_SERVICES) | {"caddy", "mailpit"}, services)
        # No identity or Press service starts without its profile (Press is off in alpha).
        self.assertFalse({name for name in services if name.startswith(("press-", "keycloak", "identity-"))})


class EdgeTest(unittest.TestCase):
    """Condition 4: the production Caddy files, with local certificates and reserved names."""

    def setUp(self):
        self.parity = load_parity()

    def test_host_names_are_reserved_names(self):
        hosts = self.parity.hosts()
        self.assertEqual(hosts["ATONOTA_ENV"], "parity")
        self.assertEqual(hosts["ATONOTA_ID_HOST"], f'pass.{hosts["ATONOTA_ID_BASE_HOST"]}')
        self.assertEqual(hosts["ATONOTA_ID_API_HOST"], f'api.{hosts["ATONOTA_ID_BASE_HOST"]}')
        names = [hosts[key] for key in (
            "ATONOTA_BASE_HOST", "ATONOTA_ID_HOST", "ATONOTA_ID_API_HOST", "ATONOTA_PRESS_HOST")]
        names += hosts["ATONOTA_TENANT_SITES"].split()
        for name in names:
            # RFC 6761 keeps .test for tests; no DNS record exists or changes.
            self.assertRegex(name, r"^[a-z0-9.-]+\.test$")

    def test_global_file_differs_only_by_local_certificates(self):
        production = read(DEPLOY / "compose/Caddyfile").splitlines()
        local = self.parity.caddyfile().splitlines()
        self.assertEqual([line for line in local if line.strip() != "local_certs"], production)
        self.assertEqual(sum(line.strip() == "local_certs" for line in local), 1)

    def test_site_file_is_the_production_template(self):
        hosts = self.parity.hosts()
        site = self.parity.site_caddy()
        self.assertNotRegex(site, r"__[A-Z_]+__")
        template = read(DEPLOY / "compose/site.caddy.template")
        self.assertEqual(len(site.splitlines()), len(template.splitlines()))
        self.assertIn(f"reverse_proxy parity-tenant:8080", site)
        self.assertIn(hosts["ATONOTA_TENANT_SITES"].split()[0] + " {", site)


class SiteSettingsTest(unittest.TestCase):
    """Condition 3: the site gets the keys of the production list, with made-up values."""

    def setUp(self):
        self.parity = load_parity()
        self.entries = settings.parse_list(DEPLOY / "settings/tenant-site.production.env.example")

    def test_sdk_defaults_are_optional_and_grant_nothing(self):
        entries = {entry.key: entry for entry in self.entries}
        for key in ("sdk_enabled_apps", "sdk_ai_fields"):
            with self.subTest(key=key):
                self.assertTrue(entries[key].optional)
        template = read(DEPLOY / "settings/tenant-site.production.env.example")
        self.assertIn("sdk_enabled_apps=[]", template.splitlines())
        self.assertIn("sdk_ai_fields={}", template.splitlines())

    def test_required_keys_are_all_written(self):
        values = self.parity.site_settings("demo.app.parity.test", lambda size: "x" * size)
        present = {key: (made_up if isinstance(made_up, str) else None) for key, made_up in values.items()}
        self.assertEqual(settings.compare(self.entries, present), [])
        self.assertLessEqual(values.keys(), {entry.key for entry in self.entries})

    def test_fixed_keys_keep_the_production_value(self):
        values = self.parity.site_settings("demo.app.parity.test", lambda size: "x" * size)
        for key in ("developer_mode", "server_script_enabled", "allow_tests", "mobile_allow_development_http"):
            self.assertNotIn(key, values)

    def test_secrets_are_generated_and_never_in_the_repository(self):
        seen = []
        self.parity.site_settings("demo.app.parity.test", lambda size: seen.append(size) or "y" * size)
        self.assertTrue(seen)
        self.assertTrue(all(size >= 32 for size in seen))
        ignored = subprocess.run(
            ["git", "-C", str(BACKEND), "check-ignore", "-q", "deploy/parity/.state/tenant.env"])
        self.assertEqual(ignored.returncode, 0)

    def test_app_list_is_the_production_list_and_the_trial_apps(self):
        tenant = read(DEPLOY / "images/tenant.Dockerfile") + read(DEPLOY / "images/tenant-trial.Dockerfile")
        added = [app for group in re.findall(r"printf '((?:\\n\w+)+)\\n' >> sites/apps.txt", tenant)
                 for app in group.split("\\n") if app]
        self.assertEqual(self.parity.APPS, ["frappe", "erpnext", *added])

    def test_every_app_left_out_names_its_issue(self):
        self.assertLessEqual(self.parity.NOT_INSTALLED.keys(), set(self.parity.APPS))
        for app, issue in self.parity.NOT_INSTALLED.items():
            self.assertRegex(issue, r"^AJA-\d+$", app)
        self.assertEqual(
            self.parity.installable_apps(),
            [app for app in self.parity.APPS if app not in self.parity.NOT_INSTALLED])

    def test_turkish_localization_is_installed(self):
        """AJA-6592: the app installs next to ERPNext, so the environment no longer leaves it out."""
        self.assertIn("tr_localization", self.parity.installable_apps())


class TextRecognitionTest(unittest.TestCase):
    """G-156 needs a text recognition tool in the tenant image."""

    def test_tenant_image_installs_the_tool_with_turkish_data(self):
        tenant = read(DEPLOY / "images/tenant.Dockerfile")
        install = re.search(r"apt-get install -y --no-install-recommends ([^;&\\]+)", tenant)
        self.assertIsNotNone(install)
        self.assertLessEqual({"tesseract-ocr", "tesseract-ocr-tur"}, set(install.group(1).split()))
        # The image keeps running as the bench user.
        self.assertRegex(tenant, r"(?ms)apt-get install.*^USER frappe$")


class CommandTest(unittest.TestCase):
    """Acceptance 6: one command opens the environment and one command closes it."""

    def test_script_has_the_commands(self):
        parity = load_parity()
        parser = parity.parser()
        for command in ("up", "down", "test", "build", "status"):
            self.assertEqual(parser.parse_args([command]).command, command)

    def test_down_keeps_the_volumes_unless_asked(self):
        parity = load_parity()
        self.assertNotIn("--volumes", parity.down_arguments(False))
        self.assertIn("--volumes", parity.down_arguments(True))


if __name__ == "__main__":
    unittest.main()
