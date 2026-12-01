"""AJA-3609, G-98: `e2e/stack up` gives the tenant the two invitation settings.

Without `keycloak_organization_id` and `mobile_identity_sync_url` the invitation endpoint
answers 503 `IdentityServiceUnavailable`. The values are local stack values only: the stack's
HTTPS relay in the identity-sync container and the ID of the stack Keycloak's `tenant1` organization.

The invitation first takes a service token from Keycloak with a secret. The token address must be
HTTPS in every environment (docs/decisions/0003-keycloak-extensions.md, the local stack service
token section). So the stack starts the merge preview's HTTPS relay (e2e/preview/session-tls.sh)
instead of opening plain HTTP in product code.
"""

import json
import runpy
import secrets
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_stack_review_accounts import COMPOSE_ORGANIZATION, KEYCLOAK_SCRIPT, REALM, FakeKeycloak  # noqa: E402
from test_stack_tenant import PREVIEW, STACK, stack_environment  # noqa: E402

LOCAL_SYNC = "https://identity-sync:9443"
LOCAL_KEYCLOAK = "https://identity-sync:9444"
SESSION_TLS = PREVIEW / "session-tls.sh"


def organization_payload(url="http://identity.localhost:6700", alias="tenant1"):
    return {
        "action": "organization",
        "keycloak_url": url,
        "admin_username": "synthetic-admin",
        "admin_password": secrets.token_urlsafe(16),
        "organization": alias,
    }


class TenantInvitationSettingsTest(unittest.TestCase):
    def test_tenant_config_carries_both_invitation_settings_with_local_values(self):
        configure = runpy.run_path(str(STACK))["configure_tenant"]
        environment = stack_environment()
        with patch.dict(configure.__globals__, {"run": Mock()}) as scope:
            configure(["compose"], environment, "org-tenant1")
            config = json.loads(scope["run"].call_args.kwargs["input"])
        self.assertEqual(config["keycloak_organization_id"], "org-tenant1")
        self.assertEqual(config["mobile_identity_sync_url"], LOCAL_SYNC)
        # The service token request carries a secret, so it goes to the relay over HTTPS.
        self.assertEqual(config["keycloak_internal_url"], LOCAL_KEYCLOAK)
        # No plain HTTP exception is needed any more.
        self.assertNotIn("mobile_allow_development_http", config)

    def test_tenant_config_refuses_an_invalid_organization_id(self):
        configure = runpy.run_path(str(STACK))["configure_tenant"]
        for organization_id in ("", "a b", "x" * 129, None):
            with self.subTest(organization_id=organization_id):
                with patch.dict(configure.__globals__, {"run": Mock(side_effect=AssertionError("ran"))}):
                    with self.assertRaises(ValueError):
                        configure(["compose"], stack_environment(), organization_id)

    def test_the_relay_serves_the_invitation_and_token_routes_on_the_configured_ports(self):
        relay = runpy.run_path(str(PREVIEW / "session_tls.py"))
        self.assertIn(("POST", "/v1/invitations"), relay["RELAY_TARGETS"]["sessions"])
        self.assertIn(
            ("POST", "/realms/platform/protocol/openid-connect/token"), relay["RELAY_TARGETS"]["keycloak"]
        )
        source = (PREVIEW / "session_tls.py").read_text()
        self.assertIn('"127.0.0.1", 9443', source)
        self.assertIn('"keycloak", 9444', source)
        # The relay certificate names the identity-sync service.
        self.assertIn("subjectAltName=DNS:identity-sync", SESSION_TLS.read_text())

    def run_up(self, relay_running=False):
        namespace = runpy.run_path(str(STACK))
        environment = {**stack_environment(), "KC_PORT": "6700"}
        script = KEYCLOAK_SCRIPT.read_text()
        commands = []

        def execute(command, env, **kwargs):
            commands.append((list(command), kwargs))
            if script in command:
                return SimpleNamespace(returncode=0, stdout='noise\n{"organization_id": "org-tenant1"}\n')
            if namespace["RELAY_PROBE"] in command:
                return SimpleNamespace(returncode=0 if relay_running else 1, stdout="")
            if command[-2:] == ["-q", "identity-sync"]:
                return SimpleNamespace(returncode=0, stdout="aaaaaaaaaaaa\n")
            if command[-2:] == ["-q", "tenant-web"]:
                return SimpleNamespace(returncode=0, stdout="bbbbbbbbbbbb\n")
            stdout = "0123456789ab" if command[-1] == "-q" else "realm-id-1"
            return SimpleNamespace(returncode=0, stdout=stdout)

        with patch.dict(
            namespace["up"].__globals__,
            {
                "check_resources": lambda *args: None,
                "config": lambda *args: {},
                "ensure_images": lambda *args: None,
                "check": lambda *args: None,
                "resources": lambda *args: (0, 0),
                "run": execute,
            },
        ):
            namespace["up"](["docker", "--context", "colima-factory"], ["compose"], environment)
        return commands, environment, script

    @staticmethod
    def position(commands, predicate):
        return next(index for index, (command, _) in enumerate(commands) if predicate(command))

    def test_up_starts_the_https_relay_before_the_tenant_settings(self):
        commands, environment, _ = self.run_up()
        tenant_script = (PREVIEW / "configure-stack-tenant.py").read_text()
        tenant_up = self.position(commands, lambda command: command[:3] == ["compose", "up", "-d"] and "tenant-web" in command)
        relay = self.position(commands, lambda command: str(SESSION_TLS) in command)
        restart = self.position(commands, lambda command: command == ["compose", "restart", "tenant-web"])
        tenant = self.position(commands, lambda command: tenant_script in command)
        self.assertLess(tenant_up, relay)
        self.assertLess(relay, restart)
        self.assertLess(restart, tenant)
        command = commands[relay][0]
        self.assertEqual(command[:2], ["bash", str(SESSION_TLS)])
        self.assertEqual(
            command[2:7], ["colima-factory", "aaaaaaaaaaaa", "bbbbbbbbbbbb", "6115", environment["KC_PORT"]]
        )
        # The relay key is written to a temporary directory and removed afterwards.
        self.assertFalse(Path(command[7]).exists())
        # No secret travels in the relay command.
        for key in ("ATONOTA_SITE_TENANT1_SERVICE_SECRET", "KC_BOOTSTRAP_ADMIN_PASSWORD"):
            self.assertNotIn(environment[key], " ".join(command))

    def test_up_keeps_a_running_relay_and_its_certificate(self):
        commands, _, _ = self.run_up(relay_running=True)
        self.assertFalse(any(str(SESSION_TLS) in command for command, _ in commands))
        self.assertFalse(any(command == ["compose", "restart", "tenant-web"] for command, _ in commands))

    def test_up_refuses_an_invalid_container_id_before_the_relay(self):
        namespace = runpy.run_path(str(STACK))
        start = namespace["start_identity_relay"]

        def execute(command, env, **kwargs):
            if namespace["RELAY_PROBE"] in command:
                return SimpleNamespace(returncode=1, stdout="")
            if str(SESSION_TLS) in command:
                raise AssertionError("relay ran")
            return SimpleNamespace(returncode=0, stdout="--not-an-id\n")

        with patch.dict(start.__globals__, {"run": execute}):
            with self.assertRaises(ValueError):
                start(["docker", "--context", "colima"], ["compose"], {"KC_PORT": "6700"})

    def test_up_reads_the_tenant_organization_and_writes_it_to_the_tenant(self):
        commands, environment, script = self.run_up()
        index = next(i for i, (command, _) in enumerate(commands) if script in command)
        command, kwargs = commands[index]
        self.assertEqual(
            command[:7], ["compose", "run", "--rm", "--no-deps", "-T", "identity-sync", "python"]
        )
        # The admin password travels on stdin only.
        self.assertNotIn(environment["KC_BOOTSTRAP_ADMIN_PASSWORD"], " ".join(command))
        payload = json.loads(kwargs["input"])
        self.assertEqual(payload["action"], "organization")
        self.assertEqual(payload["organization"], COMPOSE_ORGANIZATION)
        self.assertEqual(payload["admin_password"], environment["KC_BOOTSTRAP_ADMIN_PASSWORD"])
        tenant_script = (PREVIEW / "configure-stack-tenant.py").read_text()
        tenant_index, (_, tenant_kwargs) = next(
            (position, recorded) for position, recorded in enumerate(commands) if tenant_script in recorded[0]
        )
        self.assertLess(index, tenant_index)
        config = json.loads(tenant_kwargs["input"])
        self.assertEqual(config["keycloak_organization_id"], "org-tenant1")
        self.assertEqual(config["mobile_identity_sync_url"], LOCAL_SYNC)


class OrganizationScriptTest(unittest.TestCase):
    def setUp(self):
        self.script = runpy.run_path(str(KEYCLOAK_SCRIPT))
        self.keycloak = FakeKeycloak(json.loads(REALM.read_text())["passwordPolicy"])

    def test_an_existing_organization_gives_its_id_and_nothing_is_written(self):
        organization = self.script["organization"](organization_payload(), caller_factory=lambda *_: self.keycloak)
        self.assertEqual(organization, {"organization_id": "org-tenant1"})
        self.assertEqual([method for method, _ in self.keycloak.calls], ["GET"])

    def test_a_missing_organization_is_created_with_the_tenant_alias(self):
        del self.keycloak.organizations["org-tenant1"], self.keycloak.members["org-tenant1"]
        organization = self.script["organization"](organization_payload(), caller_factory=lambda *_: self.keycloak)
        self.assertEqual(organization, {"organization_id": "org-tenant1"})
        self.assertEqual(self.keycloak.organizations["org-tenant1"]["alias"], "tenant1")

    def test_a_remote_keycloak_or_a_bad_alias_is_refused_before_signing_in(self):
        refused = (organization_payload("https://identity.example.com"), organization_payload(alias="A B"))
        for payload in refused:
            with self.subTest(payload=payload["keycloak_url"] + " " + payload["organization"]):
                caller = Mock()
                with self.assertRaises(SystemExit):
                    self.script["organization"](payload, caller_factory=caller)
                caller.assert_not_called()

    def test_main_runs_the_organization_action_without_touching_accounts(self):
        main = self.script["main"]
        with (
            patch.dict(main.__globals__, {"http_caller": lambda *_: self.keycloak}),
            patch.object(sys, "stdin", Mock(read=Mock(return_value=json.dumps(organization_payload())))),
            patch("builtins.print") as printed,
        ):
            main()
        self.assertEqual(json.loads(printed.call_args.args[0]), {"organization_id": "org-tenant1"})
        self.assertFalse(any(path.endswith("/users") or "/users?" in path for _, path in self.keycloak.calls))


if __name__ == "__main__":
    unittest.main()
