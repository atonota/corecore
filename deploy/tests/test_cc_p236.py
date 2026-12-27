# SPDX-License-Identifier: MIT
"""CC-P236: dependency update configuration and responsible disclosure security.txt (G-115).

Exercises `.github/dependabot.yml` and `deploy/compose/security.txt` through the
constructor-injected OOP services in `deploy/security_disclosure.py`, the deployment
configuration (`release.py`, `remote/settings.py`, `Caddyfile`, `Caddyfile.inner`,
`site.caddy.template`, `site.tenantless.caddy.template`) and the real Caddy edge image.

CC-P236-A: the edge server receives a request for `/.well-known/security.txt` and returns
           the file with `Contact` (read from settings, without a person's name) and `Expires`.
CC-P236-B: when `.github/dependabot.yml` skips an ecosystem (`pip`, `npm`, or
           `github-actions`), validation fails.
"""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime
import io
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import tempfile
import unittest

DEPLOY = Path(__file__).resolve().parents[1]
REPO = DEPLOY.parent
COMPOSE = DEPLOY / "compose"
DEPENDABOT_FILE = REPO / ".github" / "dependabot.yml"
SECURITY_TXT_FILE = COMPOSE / "security.txt"

sys.dont_write_bytecode = True
sys.path.insert(0, str(DEPLOY))
sys.path.insert(0, str(DEPLOY / "remote"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import release  # noqa: E402
import security_disclosure  # noqa: E402
import settings  # noqa: E402
import test_remote  # noqa: E402

FIXED_NOW = datetime(2026, 12, 26, 12, 0, 0, tzinfo=UTC)
REQUIRED_ECOSYSTEMS = ("pip", "npm", "github-actions")
RUN_COMMAND = test_remote.RemoteScripts.run_script


class CcP236DisclosureAndDependabotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = lambda: FIXED_NOW
        self.environment = dict(os.environ)

    def edge_docker_command(self) -> list[str] | None:
        """Return a working docker CLI invocation for running the pinned Caddy image, or None."""
        configured = os.environ.get("EDGE_TEST_DOCKER")
        if configured:
            candidates = [shlex.split(configured)]
        else:
            docker_bin = shutil.which("docker")
            if docker_bin is None:
                return None
            candidates = [
                [docker_bin],
                [docker_bin, "--context", "colima-factory"],
                [docker_bin, "--context", "colima"],
            ]
        for command in candidates:
            if not command:
                continue
            try:
                probe = RUN_COMMAND(self, command[0], *command[1:], "version")
            except OSError:
                continue
            if probe.returncode == 0:
                return command
        return None

    def build_service(
        self,
        *,
        dependabot_path: Path = DEPENDABOT_FILE,
        security_txt_path: Path = SECURITY_TXT_FILE,
        repo_root: Path = REPO,
        contact_setting: str | None = None,
    ) -> security_disclosure.SecurityDisclosureService:
        def read_contact() -> str:
            if contact_setting is not None:
                return contact_setting
            prod_settings = release.load_environments()["prod"]
            return prod_settings["ATONOTA_SECURITY_CONTACT"]

        policy = security_disclosure.SecurityTxtPolicy(
            template_path=security_txt_path,
            contact_reader=read_contact,
            clock=self.clock,
        )
        auditor = security_disclosure.DependabotConfigAuditor(
            config_path=dependabot_path,
            repo_root=repo_root,
            required_ecosystems=REQUIRED_ECOSYSTEMS,
        )
        return security_disclosure.SecurityDisclosureService(
            security_txt_policy=policy,
            dependabot_auditor=auditor,
        )

    def test_two_files_exist_and_follow_required_format(self) -> None:
        self.assertTrue(DEPENDABOT_FILE.is_file(), "missing .github/dependabot.yml")
        self.assertTrue(SECURITY_TXT_FILE.is_file(), "missing deploy/compose/security.txt")

        template_text = SECURITY_TXT_FILE.read_text(encoding="utf-8")
        self.assertIn("Contact: __SECURITY_CONTACT__", template_text.splitlines())
        self.assertNotIn("@", template_text, "template must read contact address from settings")
        brand_values = release.load_brand()
        for brand_key in ("PRODUCT_NAME", "BRAND_DOMAIN", "IDENTITY_DOMAIN"):
            self.assertNotIn(brand_values[brand_key].lower(), template_text.lower())

        disclosure_service = self.build_service()
        self.assertEqual(disclosure_service.audit_all(), [])

    def test_contact_address_follows_brand_environment_and_edge_settings(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cc-p236-settings-") as scratch_dir:
            scratch = Path(scratch_dir)
            brand_path = scratch / "brand.env"
            brand_path.write_text(
                "PRODUCT_NAME=Ornek Urun\nBRAND_DOMAIN=ornek-alan.test\nIDENTITY_DOMAIN=kimlik-alan.test\n",
                encoding="utf-8",
            )
            env_dir = scratch / "environments"
            shutil.copytree(DEPLOY / "environments", env_dir)
            loaded = release.load_environments(env_dir, brand_file=brand_path)
            self.assertEqual(
                loaded["prod"]["ATONOTA_SECURITY_CONTACT"],
                "mailto:security@ornek-alan.test",
            )

            # Custom environment override is honoured without editing security.txt.
            prod_env = env_dir / "prod.env"
            prod_env.write_text(
                prod_env.read_text(encoding="utf-8")
                + "\nATONOTA_SECURITY_CONTACT=https://ornek-alan.test/guvenlik-bildirimi\n",
                encoding="utf-8",
            )
            overridden = release.load_environments(env_dir, brand_file=brand_path)
            self.assertEqual(
                overridden["prod"]["ATONOTA_SECURITY_CONTACT"],
                "https://ornek-alan.test/guvenlik-bildirimi",
            )

            # Optional server override in edge.env takes precedence on public edge servers.
            edge_env = scratch / "edge.env"
            edge_env.write_text(
                "ATONOTA_ACME_EMAIL=ops@ornek-alan.test\n"
                "ATONOTA_SECURITY_CONTACT=mailto:secops@ornek-alan.test\n",
                encoding="utf-8",
            )
            edge_env.chmod(0o600)
            resolved_contact = settings.resolve_security_contact(
                edge_env, loaded["prod"]["ATONOTA_SECURITY_CONTACT"]
            )
            self.assertEqual(resolved_contact, "mailto:secops@ornek-alan.test")

            rendered = settings.render_security_txt(SECURITY_TXT_FILE, resolved_contact)
            self.assertIn("Contact: mailto:secops@ornek-alan.test", rendered.splitlines())
            self.assertTrue(
                any(line.startswith("Expires: ") for line in rendered.splitlines()),
                rendered,
            )

    def test_person_names_and_invalid_contacts_or_expired_dates_are_rejected(self) -> None:
        invalid_contacts = (
            "",
            "<mailto:security@ornek.test>",
            "Ahmet Yilmaz <ahmet@ornek.test>",
            "mailto:Ahmet Yilmaz <ahmet@ornek.test>",
            "http://ornek.test/security",
            "security@ornek.test",
            "mailto:not-an-email",
            "mailto:secops@ornek.test\nContact: mailto:injected@ornek.test",
        )
        for bad_contact in invalid_contacts:
            with self.subTest(contact=bad_contact):
                service = self.build_service(contact_setting=bad_contact)
                problems = service.security_txt_policy.problems()
                self.assertNotEqual(problems, [], f"accepted invalid contact {bad_contact!r}")

        with tempfile.TemporaryDirectory(prefix="cc-p236-expired-") as scratch_dir:
            expired_template = Path(scratch_dir) / "security.txt"
            expired_template.write_text(
                "Contact: __SECURITY_CONTACT__\nExpires: 2025-01-01T00:00:00Z\n",
                encoding="utf-8",
            )
            expired_policy = security_disclosure.SecurityTxtPolicy(
                template_path=expired_template,
                contact_reader=lambda: "mailto:security@ornek.test",
                clock=self.clock,
            )
            self.assertTrue(
                any("expired" in issue.lower() or "future" in issue.lower() for issue in expired_policy.problems()),
                expired_policy.problems(),
            )

    def test_cc_p236_a_edge_server_returns_security_txt_with_contact_and_expires(self) -> None:
        # 1. Verify both global Caddyfiles define the security_txt snippet and every site imports it.
        for caddy_name in ("Caddyfile", "Caddyfile.inner"):
            caddy_text = (COMPOSE / caddy_name).read_text(encoding="utf-8")
            self.assertIn("(security_txt)", caddy_text, caddy_name)
            self.assertIn("/.well-known/security.txt", caddy_text, caddy_name)

        for template_name in ("site.caddy.template", "site.tenantless.caddy.template"):
            template_text = (COMPOSE / template_name).read_text(encoding="utf-8")
            host_blocks = re.findall(r"(?m)^(?:__[A-Z_]+__|https://) \{$", template_text)
            self.assertGreaterEqual(len(host_blocks), 4, template_name)
            imports = re.findall(r"(?m)^\timport security_txt __ENV__$", template_text)
            self.assertEqual(len(imports), len(host_blocks), template_name)

        # 2. Render security.txt from a test setting and verify Contact + Expires lines.
        configured_contact = "mailto:security-team@cc-p236.example.test"
        disclosure_service = self.build_service(contact_setting=configured_contact)
        rendered_body = disclosure_service.security_txt_policy.render()
        parsed_fields = security_disclosure.parse_security_txt_fields(rendered_body)
        self.assertEqual(parsed_fields.get("Contact"), [configured_contact])
        self.assertIn("Expires", parsed_fields)
        self.assertEqual(len(parsed_fields["Expires"]), 1)

        # 3. Exercise the real pinned Caddy edge server container against all site block kinds.
        docker_cmd = self.edge_docker_command()
        image_match = re.search(
            r"image: (caddy:\S+)", (COMPOSE / "edge.yaml").read_text(encoding="utf-8")
        )
        self.assertIsNotNone(image_match)
        caddy_image = image_match.group(1)

        ready = False
        if docker_cmd is not None:
            inspected = RUN_COMMAND(self, docker_cmd[0], *docker_cmd[1:], "image", "inspect", caddy_image)
            ready = inspected.returncode == 0
            if not ready:
                pulled = RUN_COMMAND(self, docker_cmd[0], *docker_cmd[1:], "pull", caddy_image)
                ready = pulled.returncode == 0

        if not ready:
            if os.environ.get("GITHUB_ACTIONS") == "true":
                self.fail("CI runner must run the real Caddy edge image for CC-P236-A")
            return

        # Keep scratch folder under the home directory so Colima VM mounts see it on macOS too.
        work_folder = Path(tempfile.mkdtemp(prefix="cc-p236-edge-", dir=Path.home()))
        self.addCleanup(shutil.rmtree, work_folder)
        work_folder.chmod(0o755)
        sites_folder = work_folder / "sites"
        well_known_folder = work_folder / "web" / "ccp236" / ".well-known"
        sites_folder.mkdir(mode=0o755)
        well_known_folder.mkdir(parents=True, mode=0o755)

        site_template = (COMPOSE / "site.caddy.template").read_text(encoding="utf-8")
        site_rendered = (
            site_template.replace("__ENV__", "ccp236")
            .replace("__BASE_HOST__", "http://base.ccp236.test:8080")
            .replace("__ID_HOST__", "http://pass.ccp236.test:8080")
            .replace("__ID_API_HOST__", "http://api.ccp236.test:8080")
            .replace("__PRESS_HOST__", "http://press.ccp236.test:8080")
            .replace("__FIRST_SITE__", "demo.app.ccp236.test")
            .replace("__TENANT_SITES__", "http://demo.app.ccp236.test:8080")
            .replace("ccp236-keycloak:8080 ccp236-keycloak-peer:8080", "127.0.0.1:9000")
            .replace("ccp236-press:8080", "127.0.0.1:9000")
            .replace("ccp236-tenant:8080", "127.0.0.1:9000")
        )
        upstream_stub = 'http://127.0.0.1:9000 {\n\trespond "upstream {http.request.uri.path}" 200\n}\n'

        caddyfile_path = work_folder / "Caddyfile"
        caddyfile_path.write_text(
            (COMPOSE / "Caddyfile")
            .read_text(encoding="utf-8")
            .replace("/etc/caddy/sites", f"{work_folder}/sites")
            .replace("/srv/web", f"{work_folder}/web"),
            encoding="utf-8",
        )
        caddyfile_path.chmod(0o644)

        site_path = sites_folder / "ccp236.caddy"
        site_path.write_text(site_rendered + upstream_stub, encoding="utf-8")
        site_path.chmod(0o644)

        rendered_file = well_known_folder / "security.txt"
        rendered_file.write_text(rendered_body, encoding="utf-8")
        rendered_file.chmod(0o644)

        hosts_to_probe = (
            "base.ccp236.test:8080",
            "pass.ccp236.test:8080",
            "api.ccp236.test:8080",
            "press.ccp236.test:8080",
            "demo.app.ccp236.test:8080",
        )
        probe_commands = "\n".join(
            f'echo "HOST {host}"; wget -S -O - --header "Host: {host}" '
            f'http://127.0.0.1:8080/.well-known/security.txt 2>&1; echo'
            for host in hosts_to_probe
        )
        probe_script = work_folder / "probe.sh"
        probe_script.write_text(
            f"set -eu\n"
            f"ATONOTA_ACME_EMAIL=ops@ccp236.example.test caddy run --config {caddyfile_path} "
            f"--adapter caddyfile >/tmp/caddy.log 2>&1 &\n"
            f"caddy_pid=$!\n"
            f"trap 'kill $caddy_pid 2>/dev/null || true' EXIT\n"
            f"for attempt in $(seq 1 40); do\n"
            f"  wget -q -O /dev/null http://127.0.0.1:9000/ 2>/dev/null && break\n"
            f"  sleep 0.25\n"
            f"done\n"
            f"{probe_commands}\n"
            f'echo "API_OTHER"\n'
            f'wget -S -O - --header "Host: api.ccp236.test:8080" http://127.0.0.1:8080/other 2>&1 || true\n',
            encoding="utf-8",
        )
        probe_script.chmod(0o755)

        completed = RUN_COMMAND(
            self,
            docker_cmd[0],
            *docker_cmd[1:],
            "run",
            "--rm",
            "--network",
            "none",
            "--volume",
            f"{work_folder}:{work_folder}:ro",
            "--entrypoint",
            "sh",
            caddy_image,
            str(probe_script),
        )
        output_before_other, marker_sep, tail_output = completed.stdout.partition("API_OTHER")
        self.assertEqual(marker_sep, "API_OTHER", completed.stdout + completed.stderr)
        responses: dict[str, str] = {}
        for section in output_before_other.split("HOST ")[1:]:
            host_header, newline_sep, raw_answer = section.partition("\n")
            self.assertEqual(newline_sep, "\n")
            responses[host_header.strip()] = raw_answer

        self.assertEqual(set(responses), set(hosts_to_probe), completed.stdout + completed.stderr)
        for host_header, raw_answer in responses.items():
            with self.subTest(host=host_header):
                self.assertIn(" 200 OK", raw_answer, raw_answer)
                self.assertIn("content-type: text/plain; charset=utf-8", raw_answer.lower())
                self.assertIn("x-content-type-options: nosniff", raw_answer.lower())
                self.assertNotIn("\n  server:", raw_answer.lower())
                self.assertIn(f"Contact: {configured_contact}", raw_answer)
                self.assertIn(f"Expires: {parsed_fields['Expires'][0]}", raw_answer)
                self.assertNotIn("upstream ", raw_answer)
        self.assertIn("404 Not Found", tail_output, tail_output)

    def test_cc_p236_b_dependabot_missing_an_ecosystem_fails_validation(self) -> None:
        self.assertTrue(DEPENDABOT_FILE.is_file(), "missing .github/dependabot.yml")
        parsed = security_disclosure.parse_dependabot_yaml(
            DEPENDABOT_FILE.read_text(encoding="utf-8")
        )
        configured_updates = parsed["updates"]
        present_ecosystems = {entry["package-ecosystem"] for entry in configured_updates}
        self.assertEqual(present_ecosystems, set(REQUIRED_ECOSYSTEMS))

        for omitted_ecosystem in REQUIRED_ECOSYSTEMS:
            with self.subTest(omitted=omitted_ecosystem), tempfile.TemporaryDirectory(
                prefix="cc-p236-b-"
            ) as scratch_dir:
                reduced_updates = [
                    entry
                    for entry in configured_updates
                    if entry.get("package-ecosystem") != omitted_ecosystem
                ]
                reduced_yaml = security_disclosure.render_dependabot_yaml(
                    version=2,
                    updates=reduced_updates,
                )
                candidate_path = Path(scratch_dir) / "dependabot.yml"
                candidate_path.write_text(reduced_yaml, encoding="utf-8")
                auditor = security_disclosure.DependabotConfigAuditor(
                    config_path=candidate_path,
                    repo_root=REPO,
                    required_ecosystems=REQUIRED_ECOSYSTEMS,
                )
                found_problems = auditor.problems()
                self.assertNotEqual(
                    found_problems,
                    [],
                    f"omitting {omitted_ecosystem} must fail validation",
                )
                self.assertTrue(
                    any(omitted_ecosystem in issue for issue in found_problems),
                    found_problems,
                )
                with self.assertRaises(security_disclosure.DisclosureConfigError):
                    auditor.validate()

    def test_dependabot_rejects_fixture_or_missing_manifest_directories(self) -> None:
        bad_configs = (
            (
                "missing-directory",
                'version: 2\nupdates:\n  - package-ecosystem: "pip"\n    directory: "/does-not-exist"\n    schedule:\n      interval: "weekly"\n  - package-ecosystem: "npm"\n    directory: "/e2e"\n    schedule:\n      interval: "weekly"\n  - package-ecosystem: "github-actions"\n    directory: "/"\n    schedule:\n      interval: "weekly"\n',
            ),
            (
                "fixture-directory",
                'version: 2\nupdates:\n  - package-ecosystem: "pip"\n    directory: "/dev/security/fixtures"\n    schedule:\n      interval: "weekly"\n  - package-ecosystem: "npm"\n    directory: "/e2e"\n    schedule:\n      interval: "weekly"\n  - package-ecosystem: "github-actions"\n    directory: "/"\n    schedule:\n      interval: "weekly"\n',
            ),
            (
                "bad-version",
                'version: 1\nupdates:\n  - package-ecosystem: "pip"\n    directory: "/dev"\n    schedule:\n      interval: "weekly"\n  - package-ecosystem: "npm"\n    directory: "/e2e"\n    schedule:\n      interval: "weekly"\n  - package-ecosystem: "github-actions"\n    directory: "/"\n    schedule:\n      interval: "weekly"\n',
            ),
        )
        for case_name, yaml_content in bad_configs:
            with self.subTest(case=case_name), tempfile.TemporaryDirectory(
                prefix="cc-p236-bad-"
            ) as scratch_dir:
                candidate_path = Path(scratch_dir) / "dependabot.yml"
                candidate_path.write_text(yaml_content, encoding="utf-8")
                auditor = security_disclosure.DependabotConfigAuditor(
                    config_path=candidate_path,
                    repo_root=REPO,
                    required_ecosystems=REQUIRED_ECOSYSTEMS,
                )
                self.assertNotEqual(auditor.problems(), [], case_name)

    def test_cli_entry_point_audits_and_renders_from_settings(self) -> None:
        self.assertEqual(
            security_disclosure.main(
                [
                    "audit",
                    "--dependabot",
                    str(DEPENDABOT_FILE),
                    "--security-txt",
                    str(SECURITY_TXT_FILE),
                    "--contact",
                    "mailto:security@cc-p236.example.test",
                ]
            ),
            0,
        )
        captured_err = io.StringIO()
        with contextlib.redirect_stderr(captured_err):
            rejected_code = security_disclosure.main(
                [
                    "audit",
                    "--dependabot",
                    str(DEPENDABOT_FILE),
                    "--security-txt",
                    str(SECURITY_TXT_FILE),
                    "--contact",
                    "Kisi Adi <kisi@cc-p236.example.test>",
                ]
            )
        self.assertEqual(rejected_code, 1)
        self.assertIn("person names", captured_err.getvalue())


if __name__ == "__main__":
    unittest.main()
