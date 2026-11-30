"""AJA-3609, G-98: `e2e/stack up` gives the tenant the two invitation settings.

Without `keycloak_organization_id` and `mobile_identity_sync_url` the invitation endpoint
answers 503 `IdentityServiceUnavailable`. The values are local stack values only: the stack's
identity-sync alias and the ID of the stack Keycloak's `tenant1` organization.
"""

import json
import runpy
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_stack_review_accounts import COMPOSE_ORGANIZATION, KEYCLOAK_SCRIPT, REALM, FakeKeycloak  # noqa: E402
from test_stack_tenant import PREVIEW, STACK, stack_environment  # noqa: E402

LOCAL_SYNC = "http://identity-sync.localhost:6115"


def organization_payload(url="http://identity.localhost:6700", alias="tenant1"):
    return {
        "action": "organization",
        "keycloak_url": url,
        "admin_username": "synthetic-admin",
        "admin_password": "synthetic-value",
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
        # identity-sync answers plain HTTP only on the stack network. The client accepts that
        # only with developer_mode (dev/bootstrap.py) and this switch.
        self.assertEqual(config["mobile_allow_development_http"], 1)

    def test_tenant_config_refuses_an_invalid_organization_id(self):
        configure = runpy.run_path(str(STACK))["configure_tenant"]
        for organization_id in ("", "a b", "x" * 129, None):
            with self.subTest(organization_id=organization_id):
                with patch.dict(configure.__globals__, {"run": Mock(side_effect=AssertionError("ran"))}):
                    with self.assertRaises(ValueError):
                        configure(["compose"], stack_environment(), organization_id)

    def test_the_sync_address_is_the_stack_alias_of_identity_sync(self):
        compose = (STACK.parents[1] / "dev/compose.identity-sync.yaml").read_text()
        self.assertIn("- identity-sync.localhost", compose)
        self.assertIn(":6115", compose)

    def test_up_reads_the_tenant_organization_and_writes_it_to_the_tenant(self):
        namespace = runpy.run_path(str(STACK))
        environment = stack_environment()
        script = KEYCLOAK_SCRIPT.read_text()
        commands = []

        def execute(command, env, **kwargs):
            commands.append((list(command), kwargs))
            if script in command:
                return SimpleNamespace(returncode=0, stdout='noise\n{"organization_id": "org-tenant1"}\n')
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
            namespace["up"](["docker"], ["compose"], environment)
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
